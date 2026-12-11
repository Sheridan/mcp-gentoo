"""Parsers and collectors for the network report sections
(capability: ``host-information``).

Everything here is local configuration: the resolver file, sysfs interface
facts, the kernel's address and routing tables from procfs, and IPv4
addresses through the ``SIOCGIFADDR``/``SIOCGIFNETMASK`` ioctls (verified
on the reference host). No function in this module probes the reachability
of any address — the spec excludes connectivity checks, and the report
carries configuration only.

The routing parsers follow the kernel's own print formats:
``/proc/net/route`` (little-endian 32-bit hex words) and
``/proc/net/ipv6_route`` (``ipv6_route_native_seq_show`` in
net/ipv6/ip6_fib.c: destination, prefix length, source, source prefix
length, gateway, metric, refcount, a constant zero, flags, device —
addresses as 32 hex digits in network byte order).
"""

from __future__ import annotations

import fcntl
import ipaddress
import socket
import struct
from pathlib import Path
from typing import Any

_SIOCGIFADDR = 0x8915
_SIOCGIFNETMASK = 0x891B
_IFREQ_SIZE = 256
"""A generous ``struct ifreq`` buffer: the kernel reads the 16-byte name
and writes the ``sockaddr`` back."""

_ADDR_OFFSET = 20
"""The ``sin_addr`` offset inside the returned buffer: 16 name bytes, the
2-byte family, the 2-byte port."""

_IFNAMSIZ_BYTES = 15
"""Interface names are NUL-terminated in the kernel's 16-byte field."""


def collect_resolver(etc: Path) -> dict[str, Any]:
    """The resolver configuration parsed from ``<etc>/resolv.conf``."""
    text = (etc / "resolv.conf").read_text(encoding="utf-8")
    return parse_resolv(text)


def parse_resolv(text: str) -> dict[str, list[str]]:
    """The nameservers, search domains, and options of a resolv.conf.

    Comments and unknown directives are ignored; ``domain`` lines fold
    into the search domains (the two are synonyms in resolver semantics).
    An empty result is a valid configuration, not an error.
    """
    nameservers: list[str] = []
    search: list[str] = []
    options: list[str] = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        directive, _, rest = line.partition(" ")
        values = rest.split()
        key = directive.lower()
        if key == "nameserver":
            nameservers.extend(values)
        elif key in ("search", "domain"):
            search.extend(values)
        elif key == "options":
            options.extend(values)
    return {"nameservers": nameservers, "search": search, "options": options}


def collect_interfaces(sys: Path, proc: Path) -> list[dict[str, Any]]:
    """Every interface of the server's network namespace with its state,
    addresses, routes, and statistics.

    The interface facts come from ``<sys>/class/net``; the address and
    routing tables are read once and grouped by interface. A missing
    ``if_inet6``/``route``/``ipv6_route`` file means the kernel exposes no
    such table, and the entries are empty — an unreadable one propagates
    its ``OSError`` to the section mapping. An interface whose IPv4 query
    fails (no IPv4 address, or it vanished between listing and query)
    reports an empty ``addresses_ipv4``: the ioctl is the kernel's answer
    and it says there is none to report.
    """
    net_root = sys / "class/net"
    ipv6_addresses = parse_if_inet6(_read_or_empty(proc / "net" / "if_inet6"))
    routes_v4 = parse_route_v4(_read_or_empty(proc / "net" / "route"))
    routes_v6 = parse_route_v6(_read_or_empty(proc / "net" / "ipv6_route"))
    interfaces: list[dict[str, Any]] = []
    for entry in sorted(net_root.iterdir()):
        if not entry.is_dir():
            continue
        name = entry.name
        interfaces.append(
            {
                "name": name,
                "operstate": _read_text_or_none(entry / "operstate"),
                "mac_address": _read_text_or_none(entry / "address"),
                "mtu": _read_int(entry / "mtu"),
                "statistics": _read_statistics(entry / "statistics"),
                "addresses_ipv4": _ipv4_addresses(name),
                "addresses_ipv6": [
                    address for address in ipv6_addresses if address["interface"] == name
                ],
                "routes_ipv4": [route for route in routes_v4 if route["interface"] == name],
                "routes_ipv6": [route for route in routes_v6 if route["interface"] == name],
            }
        )
    return interfaces


def parse_if_inet6(text: str) -> list[dict[str, Any]]:
    """The IPv6 addresses of ``/proc/net/if_inet6``.

    Each line is the address (32 hex digits, network byte order), the
    interface index, the prefix length, the scope, the flags, and the
    interface name; the report keeps the address, prefix length, scope,
    and interface.
    """
    entries: list[dict[str, Any]] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        fields = line.split()
        if len(fields) < 6:
            raise ValueError(f"malformed if_inet6 line: {line!r}")
        try:
            address = socket.inet_ntop(socket.AF_INET6, bytes.fromhex(fields[0]))
            prefix_length = int(fields[2], 16)
            scope = int(fields[3], 16)
        except ValueError as exc:
            raise ValueError(f"malformed if_inet6 line {line!r}: {exc}") from None
        entries.append(
            {
                "address": address,
                "prefix_length": prefix_length,
                "scope": scope,
                "interface": fields[5],
            }
        )
    return entries


def parse_route_v4(text: str) -> list[dict[str, Any]]:
    """The IPv4 routing table of ``/proc/net/route``.

    Destination, gateway, and mask are little-endian 32-bit hex words; the
    metric is decimal and the flags are hex. Each entry keeps the
    interface, destination, prefix length (derived from the mask; null
    when the mask is not contiguous), gateway, metric, and the raw flags
    word.
    """
    routes: list[dict[str, Any]] = []
    for line in text.splitlines():
        if not line.strip() or line.startswith("Iface"):
            continue
        fields = line.split()
        if len(fields) < 8:
            raise ValueError(f"malformed route line: {line!r}")
        interface, dest_hex, gw_hex, flags_hex, _refcnt, _use, metric_hex, mask_hex = fields[:8]
        try:
            destination = _decode_v4(dest_hex)
            gateway = _decode_v4(gw_hex)
            netmask = _decode_v4(mask_hex)
            prefix_length: int | None
            try:
                prefix_length = ipaddress.IPv4Network(f"0.0.0.0/{netmask}").prefixlen
            except ValueError:
                prefix_length = None
            metric = int(metric_hex)
            flags = int(flags_hex, 16)
        except ValueError as exc:
            raise ValueError(f"malformed route line {line!r}: {exc}") from None
        routes.append(
            {
                "interface": interface,
                "destination": destination,
                "prefix_length": prefix_length,
                "gateway": gateway,
                "metric": metric,
                "flags": flags,
            }
        )
    return routes


def parse_route_v6(text: str) -> list[dict[str, Any]]:
    """The IPv6 routing table of ``/proc/net/ipv6_route``.

    The kernel's device column can be absent (a NULL device prints eight
    spaces that ``split()`` drops), so entries carry an empty ``interface``
    then. The report keeps destination, prefix length, gateway, metric,
    the raw flags word, and interface.
    """
    routes: list[dict[str, Any]] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        fields = line.split()
        if len(fields) < 9:
            raise ValueError(f"malformed ipv6 route line: {line!r}")
        try:
            destination = _decode_v6(fields[0])
            prefix_length = int(fields[1], 16)
            gateway = _decode_v6(fields[4])
            metric = int(fields[5], 16)
            flags = int(fields[8], 16)
        except ValueError as exc:
            raise ValueError(f"malformed ipv6 route line {line!r}: {exc}") from None
        interface = fields[9] if len(fields) > 9 else ""
        routes.append(
            {
                "destination": destination,
                "prefix_length": prefix_length,
                "gateway": gateway,
                "metric": metric,
                "flags": flags,
                "interface": interface,
            }
        )
    return routes


def _decode_v4(hex_word: str) -> str:
    try:
        raw = bytes.fromhex(hex_word)
    except ValueError:
        raise ValueError(f"malformed IPv4 hex word {hex_word!r}") from None
    if len(raw) != 4:
        raise ValueError(f"IPv4 hex word {hex_word!r} is not 32 bits")
    return socket.inet_ntop(socket.AF_INET, raw[::-1])


def _decode_v6(hex_address: str) -> str:
    try:
        raw = bytes.fromhex(hex_address)
    except ValueError:
        raise ValueError(f"malformed IPv6 hex address {hex_address!r}") from None
    if len(raw) != 16:
        raise ValueError(f"IPv6 address {hex_address!r} is not 128 bits")
    return socket.inet_ntop(socket.AF_INET6, raw)


def _ipv4_addresses(name: str) -> list[dict[str, Any]]:
    """The interface's primary IPv4 address and netmask through the
    ``SIOCGIFADDR``/``SIOCGIFNETMASK`` ioctls.

    Empty when the interface has no IPv4 address or the query fails. The
    ioctl reports the primary address only; secondary (alias) addresses
    are not enumerated — a documented scope limit, not hidden data: the
    kernel exposes no stdlib path to them.
    """
    request = struct.pack("256s", name.encode("utf-8")[:_IFNAMSIZ_BYTES])
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            address = _ioctl_word(sock.fileno(), _SIOCGIFADDR, request)
            netmask = _ioctl_word(sock.fileno(), _SIOCGIFNETMASK, request)
    except OSError:
        return []
    prefix_length: int | None
    try:
        prefix_length = ipaddress.IPv4Network(f"0.0.0.0/{netmask}").prefixlen
    except ValueError:
        prefix_length = None
    return [{"address": address, "netmask": netmask, "prefix_length": prefix_length}]


def _ioctl_word(fd: int, request_code: int, request: bytes) -> str:
    response = fcntl.ioctl(fd, request_code, request)
    return socket.inet_ntoa(response[_ADDR_OFFSET : _ADDR_OFFSET + 4])


def _read_or_empty(path: Path) -> str:
    """A kernel table file's content; a missing file means the kernel
    exposes no such table (empty), any other ``OSError`` propagates."""
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def _read_int(path: Path) -> int | None:
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _read_text_or_none(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def _read_statistics(stats_dir: Path) -> dict[str, int | str]:
    """Every counter file of the interface's ``statistics`` directory, as
    integers where they parse and raw strings otherwise."""
    statistics: dict[str, int | str] = {}
    if not stats_dir.is_dir():
        return statistics
    for entry in sorted(stats_dir.iterdir()):
        if not entry.is_file():
            continue
        text = entry.read_text(encoding="utf-8", errors="replace").strip()
        try:
            statistics[entry.name] = int(text)
        except ValueError:
            statistics[entry.name] = text
    return statistics
