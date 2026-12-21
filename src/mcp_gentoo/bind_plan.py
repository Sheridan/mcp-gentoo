"""The bind plan: what ``server.host`` names, and how interfaces enumerate.

The configuration loader validates ``server.host`` and derives a normalized
:class:`BindPlan` from it (design decision 2 in the ``wildcard-bind-addresses``
change): the raw string stays for display, log records, and the auth-URL
derivation, while the plan drives the two things that act on the value — the
serve path (which sockets to create) and the transport-security posture
(design decision 4, ADR 0038).

The five kinds:

- ``single`` — ``localhost`` or a specific IP literal: today's behavior,
  uvicorn binds the address from the string;
- ``v4-wildcard`` — ``0.0.0.0``, every IPv4 address;
- ``v6-wildcard`` — ``::``, every IPv6 address;
- ``dual`` — ``all``, both wildcard families;
- ``interface`` — a network interface name, expanded at load time into the
  interface's bindable addresses.

Interface enumeration is a single ``getifaddrs(3)`` call via ctypes (design
decision 3): no runtime dependency, one source for both families, and the
addresses arrive as plain literals — no ``sin6_scope_id`` anywhere. The
filters (:func:`is_bindable_address`) keep the routable scopes plus loopback
and drop the link-local families; that dropping is what makes the whole
feature scope-id-free. The project is Gentoo-only, so the Linux-only API is
not a portability concern.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import ipaddress
import socket
from dataclasses import dataclass
from typing import Any, Literal

BindKind = Literal["single", "v4-wildcard", "v6-wildcard", "dual", "interface"]
"""The bind-plan families — the kinds :func:`parse_bind_host` produces."""


@dataclass(frozen=True, slots=True)
class BindPlan:
    """The normalized bind selection ``server.host`` configures.

    Attributes:
        kind: The selection family (the module docstring lists them).
        host: The configured value verbatim — display, log records, and the
            auth-URL derivation keep using it.
        addresses: The ``interface`` kind's expanded bindable addresses, in
            enumeration order; empty for every other kind.
    """

    kind: BindKind
    host: str
    addresses: tuple[str, ...]


_HOST_VOCABULARY = (
    "'localhost', a specific IP address (IPv4 or IPv6, loopback or an "
    "interface address), 'all', '0.0.0.0', '::', or the name of a network "
    "interface of this machine"
)
"""The whole accepted vocabulary, for the refusal message that names it."""


def parse_bind_host(host: str) -> BindPlan:
    """Derive the bind plan for a ``server.host`` value (design decision 1).

    The fixed order: the reserved magic words match exactly and
    case-sensitively — ``all`` is never an interface lookup, so no interface
    name can shadow a magic word; then ``localhost``; then IP literals;
    then the interface-name lookup (``socket.if_nametoindex`` — the
    kernel's own existence semantics), expanded into the interface's
    bindable addresses.

    Args:
        host: The ``server.host`` value as a string (the loader has already
            refused the non-string shape).

    Returns:
        The normalized :class:`BindPlan`.

    Raises:
        ValueError: The value is outside the vocabulary, carries an IPv6
            scope id, or names an interface with no bindable address. The
            messages are written to follow the key name; the loader wraps
            them into its file-and-key ``ConfigError``.
    """
    if "%" in host:
        # ipaddress parses scope ids, so "::1%lo" is a valid address with a
        # scope; the service binds plain address literals, and a scope id
        # makes the bind interface-specific for no benefit here.
        raise ValueError(
            f"{host!r} must not carry an IPv6 scope id; "
            "the service binds plain address literals only"
        )
    if host == "all":
        return BindPlan(kind="dual", host=host, addresses=())
    if host == "0.0.0.0":
        return BindPlan(kind="v4-wildcard", host=host, addresses=())
    if host == "::":
        return BindPlan(kind="v6-wildcard", host=host, addresses=())
    if host == "localhost":
        return BindPlan(kind="single", host=host, addresses=())
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if address.is_unspecified:
            # "::0" and friends parse as the unspecified address — they are
            # not specific unicast addresses, and the wildcard binds must be
            # reachable only through the exact magic words, whose filter-off
            # posture is documented (ADR 0038).
            raise ValueError(
                f"{host!r} is an unspecified address — the wildcard binds are "
                "configured as the exact words 'all', '0.0.0.0', or '::'"
            )
        return BindPlan(kind="single", host=host, addresses=())
    try:
        socket.if_nametoindex(host)
    except OSError:
        raise ValueError(f"must be {_HOST_VOCABULARY}; got {host!r}") from None
    addresses = enumerate_interface_addresses(host)
    if not addresses:
        # A service that listens nowhere while reporting success is worse
        # than a loud failure (design decision 3).
        raise ValueError(
            f"{host!r} names a network interface of this machine that has "
            "no bindable address — link-local addresses are never bound"
        )
    return BindPlan(kind="interface", host=host, addresses=addresses)


_V6_KEPT_NETWORKS: tuple[ipaddress.IPv6Network, ...] = (
    ipaddress.IPv6Network("2000::/3"),  # global unicast
    ipaddress.IPv6Network("fc00::/7"),  # unique local
    ipaddress.IPv6Network("::1/128"),  # loopback — symmetric with 127.0.0.0/8
)
"""The IPv6 ranges an interface bind keeps (design decision 3)."""

_V4_DROPPED_NETWORK = ipaddress.IPv4Network("169.254.0.0/16")
"""The IPv4 range an interface bind drops — APIPA link-local, the same
principle as ``fe80::/10`` applied by analogy."""


def is_bindable_address(address: str) -> bool:
    """Whether an enumerated address survives the interface-bind filter.

    IPv6 keeps the global unicast (``2000::/3``) and Unique Local
    (``fc00::/7``) ranges plus loopback (``::1``); everything else — the
    link-local ``fe80::/10`` family above all — is dropped, which is what
    keeps every bind scope-id-free. IPv4 keeps every assigned address
    except the APIPA link-local ``169.254.0.0/16``.

    The kernel's ``scope`` label is deliberately not the filter: the filter
    is prefix-based (design decision 3).
    """
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv4Address):
        return ip not in _V4_DROPPED_NETWORK
    return any(ip in network for network in _V6_KEPT_NETWORKS)


class _Sockaddr(ctypes.Structure):
    """``struct sockaddr`` — only the family field is read."""

    _fields_ = [("sa_family", ctypes.c_ushort)]


class _SockaddrIn(ctypes.Structure):
    """``struct sockaddr_in`` — the IPv4 address field."""

    _fields_ = [
        ("sin_family", ctypes.c_ushort),
        ("sin_port", ctypes.c_ushort),
        ("sin_addr", ctypes.c_ubyte * 4),
    ]


class _SockaddrIn6(ctypes.Structure):
    """``struct sockaddr_in6`` — the IPv6 address field."""

    _fields_ = [
        ("sin6_family", ctypes.c_ushort),
        ("sin6_port", ctypes.c_ushort),
        ("sin6_flowinfo", ctypes.c_uint),
        ("sin6_addr", ctypes.c_ubyte * 16),
        ("sin6_scope_id", ctypes.c_uint),
    ]


class _IfAddrs(ctypes.Structure):
    """``struct ifaddrs`` — the ``getifaddrs(3)`` list node.

    The fields are declared below, after the self-referential pointer type
    exists; the order and widths mirror the glibc definition exactly (the
    ``ifa_broadaddr``/``ifa_dstaddr`` union is pointer-sized and declared
    as one field). Only ``ifa_name`` and ``ifa_addr`` are read.
    """


_IfAddrsPtr = ctypes.POINTER(_IfAddrs)

_IfAddrs._fields_ = [
    ("ifa_next", _IfAddrsPtr),
    ("ifa_name", ctypes.c_char_p),
    ("ifa_flags", ctypes.c_uint),
    ("ifa_addr", ctypes.POINTER(_Sockaddr)),
    ("ifa_netmask", ctypes.POINTER(_Sockaddr)),
    ("ifa_ifu", ctypes.POINTER(_Sockaddr)),
    ("ifa_data", ctypes.c_void_p),
]

_libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
"""The C library — ``getifaddrs`` and ``freeifaddrs``, nothing else."""

_libc.getifaddrs.argtypes = [ctypes.POINTER(_IfAddrsPtr)]
_libc.getifaddrs.restype = ctypes.c_int
_libc.freeifaddrs.argtypes = [_IfAddrsPtr]
_libc.freeifaddrs.restype = None


def _decode_address(addr: Any) -> str | None:
    """Decode one ``ifa_addr`` to its text form, or ``None`` for other families.

    ``inet_ntop`` forms — compressed IPv6, no scope id: the decoded literal
    is all a ``bind(2)`` call needs.
    """
    family = addr.contents.sa_family
    if family == socket.AF_INET:
        view4 = ctypes.cast(addr, ctypes.POINTER(_SockaddrIn)).contents
        return socket.inet_ntop(socket.AF_INET, bytes(view4.sin_addr))
    if family == socket.AF_INET6:
        view6 = ctypes.cast(addr, ctypes.POINTER(_SockaddrIn6)).contents
        return socket.inet_ntop(socket.AF_INET6, bytes(view6.sin6_addr))
    return None


def enumerate_interface_addresses(name: str) -> tuple[str, ...]:
    """The bindable addresses of network interface *name*, in enumeration order.

    One ``getifaddrs(3)`` call returns every address of every interface; the
    entries for *name* are decoded to plain literals and passed through
    :func:`is_bindable_address`.

    Args:
        name: The interface name (the caller has checked it exists —
            ``socket.if_nametoindex``).

    Returns:
        The bindable addresses, possibly empty — an existing interface may
        carry only link-local addresses; the caller turns that into the
        startup failure.

    Raises:
        OSError: ``getifaddrs`` itself failed — a host-level fault, never a
            configuration answer.
    """
    head = _IfAddrsPtr()
    if _libc.getifaddrs(ctypes.byref(head)) != 0:
        raise OSError(ctypes.get_errno(), f"getifaddrs failed while enumerating {name!r}")
    addresses: list[str] = []
    try:
        entry = head
        while entry:
            node = entry.contents
            if (node.ifa_name or b"").decode("utf-8", "replace") == name and node.ifa_addr:
                decoded = _decode_address(node.ifa_addr)
                if decoded is not None and is_bindable_address(decoded):
                    addresses.append(decoded)
            entry = node.ifa_next
    finally:
        _libc.freeifaddrs(head)
    return tuple(addresses)
