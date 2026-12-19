"""Running behind a reverse proxy.

ManyPens does not speak TLS itself; in production a reverse proxy (docs/reverse-proxy.md) takes the
connections of the browsers and agents and passes them on. Then every connection comes from the
proxy, which reports the address of the client in `X-Forwarded-For` and the scheme the client used
(http or https) in `X-Forwarded-Proto`. Anyone can send these headers, so they count only on
connections from an address in the setting `trusted_proxies` (IP addresses and networks). It is
empty by default: then no one's forwarding headers count, not even those of the local machine.

ForwardedHeaders writes the address of the client and the scheme into the ASGI scope (`client`,
`scheme`) before any other part of the application sees the connection, for HTTP and for the
realtime channel alike. Everything reads them from there: the rate limits and the lock after failed
sign-ins (manypens.core.ratelimit.client_ip), the limit of guests per address on the realtime
channel, the access log, the secure cookies, and the origin check of the realtime channel.
`X-Forwarded-Host` and `Forwarded` are never read: the proxy passes the host on in `Host`.
"""

import ipaddress
from collections.abc import Iterable

Address = ipaddress.IPv4Address | ipaddress.IPv6Address
Network = ipaddress.IPv4Network | ipaddress.IPv6Network

EXAMPLES = "for example 127.0.0.1, 10.0.0.0/8, or ::1"


def parse_networks(entries: Iterable[str]) -> tuple[Network, ...]:
    """The networks of `trusted_proxies`; a single address is a network of one address. Raises
    ValueError for an entry that is neither (a host name included: the proxy has to be named by its
    address)."""
    networks = []
    for entry in entries:
        try:
            networks.append(ipaddress.ip_network(entry.strip(), strict=True))
        except ValueError:
            raise ValueError(f"{entry!r} is not an IP address or network ({EXAMPLES})") from None
    return tuple(networks)


def normalized(entries: Iterable[str]) -> list[str]:
    """`trusted_proxies` in a canonical spelling (a single address without /32 or /128); raises
    ValueError like parse_networks."""
    return [
        str(n.network_address) if n.num_addresses == 1 else str(n) for n in parse_networks(entries)
    ]


def parse_address(value: str) -> Address | None:
    """An address as proxies write it into X-Forwarded-For: 192.0.2.1, 192.0.2.1:1234, 2001:db8::1,
    [2001:db8::1], or [2001:db8::1]:1234. None for anything else (a host name, "unknown", an
    obfuscated identifier, an empty entry). An IPv4 address in IPv6 form (::ffff:192.0.2.1, from a
    server that listens on IPv6) counts as the IPv4 address."""
    value = value.strip()
    if value.startswith("["):
        end = value.find("]")
        rest = value[end + 1 :] if end != -1 else ""
        if end == -1 or (rest and not (rest.startswith(":") and rest[1:].isdigit())):
            return None
        value = value[1:end]
    elif value.count(":") == 1:  # IPv4 with a port; an IPv6 address has at least two colons
        value, port = value.split(":")
        if not port.isdigit():
            return None
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return address.ipv4_mapped
    return address


def trusted(address: Address, networks: tuple[Network, ...]) -> bool:
    return any(address in network for network in networks)


def client_address(
    peer: Address, forwarded_for: list[str], networks: tuple[Network, ...]
) -> Address:
    """The client behind a chain of proxies, for a connection from the trusted proxy `peer`.

    X-Forwarded-For lists the addresses a request came through, the client first: every proxy
    appends the address it received the request from. So the list is read from the right. As long as
    an address is that of a trusted proxy, the request came through that proxy, and the entry left
    of it names the next hop. The first address that is not a trusted proxy is the client; whatever
    stands left of it was written by the client itself and is not believed (a client cannot slip in
    an address by sending the header itself). An entry that is not an address ends the walk: then
    the address known last, that of a trusted proxy, counts. If every entry is a trusted proxy, the
    first one is the client (a request from within the network of the proxies)."""
    current = peer
    for entry in reversed(forwarded_for):
        if not trusted(current, networks):
            break
        address = parse_address(entry)
        if address is None:
            break
        current = address
    return current


def forward(scope: dict, networks: tuple[Network, ...]) -> None:
    """Puts the address of the client and the scheme into the scope if the connection comes from a
    trusted proxy; otherwise leaves the scope as it is."""
    client = scope.get("client")
    peer = parse_address(client[0]) if client else None
    if peer is None or not trusted(peer, networks):
        return
    forwarded_for: list[str] = []
    proto = None
    for name, value in scope.get("headers", []):
        if name == b"x-forwarded-for":
            forwarded_for.extend(value.decode("latin-1").split(","))
        elif name == b"x-forwarded-proto":
            # The last value: the one the nearest proxy wrote (it overwrites or appends to what it
            # received).
            proto = value.decode("latin-1").split(",")[-1].strip().lower()
    if forwarded_for:
        address = client_address(peer, forwarded_for, networks)
        if address != peer:
            scope["client"] = (str(address), 0)
    if proto in ("http", "https"):
        scope["scheme"] = (
            proto if scope["type"] == "http" else {"http": "ws", "https": "wss"}[proto]
        )


class ForwardedHeaders:
    """ASGI middleware: takes the address of the client and the scheme from the forwarding headers
    of a trusted proxy (see the module). It changes the scope in place, so the access log of the
    server shows the address of the client as well. Without trusted proxies it does nothing."""

    def __init__(self, app, trusted: Iterable[str]) -> None:
        self.app = app
        self.networks = parse_networks(trusted)

    async def __call__(self, scope, receive, send) -> None:
        if self.networks and scope["type"] in ("http", "websocket"):
            forward(scope, self.networks)
        await self.app(scope, receive, send)
