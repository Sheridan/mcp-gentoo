"""Parsers and collectors for the network report sections
(capability: ``host-information``).

Everything here is local configuration: the resolver file, sysfs interface
facts, the kernel's address and routing tables from procfs, and the IPv4
address table from one netlink ``RTM_GETADDR`` dump (verified on the
reference host). No function in this module probes the reachability of any
address — the spec excludes connectivity checks, and the report carries
configuration only.

The routing parsers follow the kernel's own print formats:
``/proc/net/route`` (little-endian 32-bit hex words) and
``/proc/net/ipv6_route`` (``ipv6_route_native_seq_show`` in
net/ipv6/ip6_fib.c: destination, prefix length, source, source prefix
length, gateway, metric, refcount, a constant zero, flags, device —
addresses as 32 hex digits in network byte order).
"""

from __future__ import annotations

import ipaddress
import socket
import struct
from pathlib import Path
from typing import Any

_NETLINK_ROUTE = 0
_RTM_GETADDR = 22
_RTM_NEWADDR = 20
_NLMSG_ERROR = 2
_NLMSG_DONE = 3
_NLM_F_REQUEST_DUMP = 0x301
"""``NLM_F_REQUEST | NLM_F_DUMP`` (root + match)."""

_IFA_ADDRESS = 1
_IFA_LOCAL = 2

_NETLINK_TIMEOUT_SECONDS: int | None = None
"""The dump's ceiling: a local kernel read answers in microseconds.

Unset until the entry point bridges ``[timeouts].netlink`` at startup
(ADR 0033); :func:`resolve_netlink_timeout` fails loudly when
unconfigured.
"""


def configure_netlink_timeout(seconds: int) -> None:
    """Bridge the configured netlink timeout; called once at startup.

    The loader has already validated the value (positive — the same domain
    call-time enforcement uses), so this only installs it.
    """
    global _NETLINK_TIMEOUT_SECONDS
    _NETLINK_TIMEOUT_SECONDS = seconds


def resolve_netlink_timeout() -> int:
    """The configured netlink socket timeout.

    Raises:
        RuntimeError: When unconfigured — a programming error surfacing as
            a server fault, never as a caller refusal.
    """
    if _NETLINK_TIMEOUT_SECONDS is None:
        raise RuntimeError(
            "the netlink timeout is not configured — the entry point must "
            "bridge [timeouts].netlink before serving"
        )
    return _NETLINK_TIMEOUT_SECONDS


_ADDR_DUMP_REQUEST = struct.pack(
    "IHHII", 24, _RTM_GETADDR, _NLM_F_REQUEST_DUMP, 1, 0
) + struct.pack("BBBBI", socket.AF_INET, 0, 0, 0, 0)
"""The ``RTM_GETADDR`` dump request: netlink header + zeroed ``ifaddrmsg``.

The 8-byte ``ifaddrmsg`` payload is not optional — a bare 16-byte header
gets no answer from the reference kernel (verified there: the dump comes
back only with the payload present). The family asks for IPv4; the IPv6
table is read from procfs, unchanged.
"""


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
    its ``OSError`` to the section mapping. The IPv4 table is one netlink
    ``RTM_GETADDR`` dump; a dump that cannot run yields the empty table
    and every interface reports an empty ``addresses_ipv4`` — the
    kernel's answer, and it says there is none to report.
    """
    net_root = sys / "class/net"
    ipv4_table = _ipv4_address_table()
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
                "addresses_ipv4": ipv4_table.get(name, []),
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


def _ipv4_address_table() -> dict[str, list[dict[str, Any]]]:
    """Every interface's IPv4 addresses, grouped by interface name.

    One netlink ``RTM_GETADDR`` dump enumerates them all — primary and
    secondary alike, which is the point: the ``SIOCGIFADDR`` ioctl this
    replaces reported the interface's primary address only. The dump is a
    configuration read, never a probe. A dump that cannot run — no
    netlink, a kernel refusal, a timeout — yields the empty table: the
    report degrades to "no IPv4 addresses", the shape every failed query
    already had per interface.
    """
    try:
        chunks = _netlink_addr_dump()
    except OSError:
        return {}
    table: dict[str, list[dict[str, Any]]] = {}
    for index, address, prefix_length in parse_addr_dump(chunks):
        try:
            name = socket.if_indextoname(index)
        except OSError:
            continue  # the interface vanished or cannot be named
        table.setdefault(name, []).append(
            {
                "address": address,
                "netmask": _netmask_for(prefix_length),
                "prefix_length": prefix_length,
            }
        )
    return table


def _netlink_addr_dump() -> list[bytes]:
    """The raw datagrams of one ``RTM_GETADDR`` dump — the socket seam."""
    chunks: list[bytes] = []
    with socket.socket(socket.AF_NETLINK, socket.SOCK_DGRAM, _NETLINK_ROUTE) as sock:
        sock.bind((0, 0))
        sock.settimeout(resolve_netlink_timeout())
        sock.send(_ADDR_DUMP_REQUEST)
        while True:
            chunk = sock.recv(65536)
            chunks.append(chunk)
            if _dump_ended(chunk):
                break
    return chunks


def _dump_ended(chunk: bytes) -> bool:
    """Whether *chunk* carries ``NLMSG_DONE`` or ``NLMSG_ERROR`` — the dump's end."""
    off = 0
    while off + 16 <= len(chunk):
        length, mtype = struct.unpack_from("IHH", chunk, off)[:2]
        if length < 16:
            return True
        if mtype in (_NLMSG_DONE, _NLMSG_ERROR):
            return True
        off += (length + 3) & ~3
    return False


def parse_addr_dump(chunks: list[bytes]) -> list[tuple[int, str, int]]:
    """The ``(ifindex, address, prefixlen)`` triples of an address dump.

    Pure — synthetic datagrams exercise the whole walk without a socket.
    Only ``RTM_NEWADDR`` messages of the ``AF_INET`` family contribute;
    the walk stops at ``NLMSG_DONE``/``NLMSG_ERROR`` and skips malformed
    messages rather than failing the table.
    """
    triples: list[tuple[int, str, int]] = []
    for chunk in chunks:
        off = 0
        while off + 16 <= len(chunk):
            length, mtype = struct.unpack_from("IHH", chunk, off)[:2]
            if length < 16:
                return triples
            if mtype in (_NLMSG_DONE, _NLMSG_ERROR):
                return triples
            if mtype == _RTM_NEWADDR:
                triple = _parse_newaddr(chunk[off + 16 : off + length])
                if triple is not None:
                    triples.append(triple)
            off += (length + 3) & ~3
    return triples


def _parse_newaddr(body: bytes) -> tuple[int, str, int] | None:
    """One ``RTM_NEWADDR`` body (``ifaddrmsg`` + attributes) as a triple.

    ``IFA_LOCAL`` is the interface's own address when present — on a
    pointopoint link ``IFA_ADDRESS`` is the peer — and the fallback for
    messages that carry only ``IFA_ADDRESS``. Secondary (alias) addresses
    are kept: enumerating them is the dump's whole purpose.
    """
    if len(body) < 8:
        return None
    family, prefix_length = body[0], body[1]
    if family != socket.AF_INET:
        return None
    index = struct.unpack_from("I", body, 4)[0]
    local: bytes | None = None
    address: bytes | None = None
    off = 8
    while off + 4 <= len(body):
        rta_len, rta_type = struct.unpack_from("HH", body, off)
        if rta_len < 4 or off + rta_len > len(body):
            break
        payload = body[off + 4 : off + rta_len]
        if rta_type == _IFA_LOCAL:
            local = payload
        elif rta_type == _IFA_ADDRESS:
            address = payload
        off += (rta_len + 3) & ~3
    raw = local if local is not None else address
    if raw is None or len(raw) < 4:
        return None
    return index, socket.inet_ntoa(raw[:4]), prefix_length


def _netmask_for(prefix_length: int) -> str | None:
    """The dotted netmask of a prefix length; ``None`` for an impossible one."""
    try:
        return str(ipaddress.IPv4Network(f"0.0.0.0/{prefix_length}").netmask)
    except ValueError:
        return None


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
