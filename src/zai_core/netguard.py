"""Public-host check for every fetch made on someone else's behalf.

A brokered `source.fetch` asks the host to open a connection for a jailed
author, so the host must only reach what anyone on the internet could. The
check resolves the name and accepts it only if every address it resolves to is
globally reachable. Resolving is the point: `0x7f000001`, `127.1`, `0`,
`localhost.` and a name whose DNS answers `127.0.0.1` are all loopback, and no
list of spellings catches them all.

A check is only as good as the connection that follows it. `zai_core.fetch`
connects to the addresses this module returned (see
`zai_core.fetch.public_transport`), so a second DNS answer cannot swap them.
"""

from __future__ import annotations

import ipaddress
import re
import socket

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

# Embedded-IPv4 prefixes Python's `is_global` does not see through.
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_IPV4_COMPATIBLE = ipaddress.ip_network("::/96")
# What inet_aton accepts besides dotted quads: `127.1`, `0x7f000001`, `0`.
_NUMERIC_IPV4 = re.compile(r"[0-9a-fx.]+", re.IGNORECASE)


class NonPublicHostError(ValueError):
    """A host is, or resolves to, an address that is not globally reachable."""


def is_public_address(address: IPAddress) -> bool:
    """True for a globally reachable unicast address, IPv4 embeddings unwrapped."""
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return is_public_address(address.ipv4_mapped)
        if address in _NAT64:
            return is_public_address(ipaddress.IPv4Address(int(address) & 0xFFFFFFFF))
        if address in _IPV4_COMPATIBLE:
            return False
        # 6to4 and Teredo tunnel to an address the check never sees.
        if address.sixtofour is not None or address.teredo is not None:
            return False
    return address.is_global and not address.is_multicast


def _literal(host: str) -> IPAddress | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    if _NUMERIC_IPV4.fullmatch(host):
        try:
            return ipaddress.IPv4Address(socket.inet_aton(host))
        except OSError:
            return None
    return None


def public_addresses(host: str, port: int | None = None) -> list[str]:
    """Resolve `host` and return its addresses if every one of them is public.

    Raises `NonPublicHostError` when any address is not public, and `OSError`
    (`socket.gaierror`) when the name does not resolve.
    """
    name = host.strip("[]").rstrip(".")
    if not name:
        raise NonPublicHostError("empty host")
    lowered = name.lower()
    # RFC 6761: these are loopback whatever a resolver says.
    if lowered == "localhost" or lowered.endswith(".localhost"):
        raise NonPublicHostError(f"{host} is not a public host")
    literal = _literal(name)
    if literal is not None:
        addresses = [literal]
    else:
        try:
            infos = socket.getaddrinfo(name, port, type=socket.SOCK_STREAM)
        except UnicodeError as exc:  # a label over 63 characters, for one
            raise socket.gaierror(
                socket.EAI_NONAME, f"invalid host name: {exc}"
            ) from exc
        addresses = [ipaddress.ip_address(info[4][0]) for info in infos]
    if not addresses or not all(is_public_address(a) for a in addresses):
        raise NonPublicHostError(f"{host} is not a public host")
    return list(dict.fromkeys(str(address) for address in addresses))


__all__ = [
    "NonPublicHostError",
    "is_public_address",
    "public_addresses",
]
