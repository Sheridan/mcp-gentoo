"""Unit tests for the network report sections (add-host-information tasks
6.1-6.3).

Fixtures are real host formats: the reference machine's resolv.conf
(systemd-resolved stub), ``/proc/net/if_inet6``, ``/proc/net/route``, and
``/proc/net/ipv6_route`` lines in the kernel's own print order
(``ipv6_route_native_seq_show``). One test pins the spec's no-probing
contract: collecting interfaces opens no socket beyond the faked IPv4
helper.
"""

from __future__ import annotations

import socket
import struct
from pathlib import Path
from typing import Any

import pytest

from mcp_gentoo import host_info, host_info_network

RESOLV = """# This is /run/systemd/resolve/resolv.conf managed by man:systemd-resolved(8).
#
nameserver 2001:470:70c8:1::1
nameserver 10.0.0.1
search sheridan-home.local monitel.local
options edns0 trust-ad
"""

IF_INET6 = """2001047070c80001000000000000000a 03 80 00 00 internal_0
fe80000000000000c8cd8bfffecf5514 b7e 40 20 80 br-9ecc6d36c68f
00000000000000000000000000000001 01 80 10 00 lo
"""

ROUTE_V4 = """Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT
internal_0\t00000000\t0100000A\t0003\t0\t0\t1024\t00000000\t0\t0\t0
internal_0\t0000000A\t00000000\t0001\t0\t0\t1024\t000000FF\t0\t0\t0
"""

ROUTE_V6 = """00000000000000000000000000000001 80 00000000000000000000000000000000 00 00000000000000000000000000000000 00000000 00000013 00000000 80200001       lo
2001047070c80001000000000000000a 80 00000000000000000000000000000000 00 00000000000000000000000000000000 00000000 00000012 00000000 80200001 internal_0
"""


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _iface(root: Path, name: str, operstate: str, mac: str, mtu: str) -> None:
    _write(root / "class/net" / name / "operstate", operstate + "\n")
    _write(root / "class/net" / name / "address", mac + "\n")
    _write(root / "class/net" / name / "mtu", mtu + "\n")


def _net_tree(sys: Path) -> None:
    _iface(sys, "lo", "unknown", "00:00:00:00:00:00", "65536")
    _write(sys / "class/net/lo/statistics/rx_bytes", "12345\n")
    _write(sys / "class/net/lo/statistics/tx_errors", "0\n")
    _iface(sys, "eth0", "up", "a8:a1:59:88:94:e3", "1500")
    _iface(sys, "internal_0", "up", "b8:ca:3a:11:22:33", "1500")


FAKE_V4 = [{"address": "10.0.0.10", "netmask": "255.0.0.0", "prefix_length": 8}]


def test_parse_resolv_reads_the_directives() -> None:
    result = host_info_network.parse_resolv(RESOLV)
    assert result["nameservers"] == ["2001:470:70c8:1::1", "10.0.0.1"]
    assert result["search"] == ["sheridan-home.local", "monitel.local"]
    assert result["options"] == ["edns0", "trust-ad"]


def test_parse_resolv_folds_domain_into_search() -> None:
    result = host_info_network.parse_resolv("domain example.local\nnameserver 10.0.0.1\n")
    assert result["search"] == ["example.local"]


def test_parse_resolv_empty_is_valid() -> None:
    assert host_info_network.parse_resolv("# nothing\n") == {
        "nameservers": [],
        "search": [],
        "options": [],
    }


def test_parse_if_inet6_decodes_addresses() -> None:
    entries = host_info_network.parse_if_inet6(IF_INET6)
    assert entries[0] == {
        "address": "2001:470:70c8:1::a",
        "prefix_length": 128,
        "scope": 0,
        "interface": "internal_0",
    }
    assert entries[1]["address"] == "fe80::c8cd:8bff:fecf:5514"
    assert entries[1]["prefix_length"] == 64
    assert entries[1]["scope"] == 0x20


def test_parse_if_inet6_rejects_garbage() -> None:
    with pytest.raises(ValueError, match="malformed if_inet6 line"):
        host_info_network.parse_if_inet6("zz 03 80 00 00 lo\n")


def test_parse_route_v4_decodes_the_little_endian_words() -> None:
    routes = host_info_network.parse_route_v4(ROUTE_V4)
    assert len(routes) == 2
    default, linked = routes
    assert default["interface"] == "internal_0"
    assert default["destination"] == "0.0.0.0"
    assert default["prefix_length"] == 0
    assert default["gateway"] == "10.0.0.1"
    assert default["metric"] == 1024
    assert default["flags"] == 0x0003
    assert linked["destination"] == "10.0.0.0"
    assert linked["prefix_length"] == 8


def test_parse_route_v4_rejects_garbage() -> None:
    with pytest.raises(ValueError, match="malformed route line"):
        host_info_network.parse_route_v4("zzzzzzzz 0100000A 0003 0 0 1024\n")


def test_parse_route_v6_follows_the_kernel_format() -> None:
    routes = host_info_network.parse_route_v6(ROUTE_V6)
    assert len(routes) == 2
    loop = routes[0]
    assert loop["destination"] == "::1"
    assert loop["prefix_length"] == 128
    assert loop["gateway"] == "::"
    assert loop["metric"] == 0
    assert loop["flags"] == 0x80200001
    assert loop["interface"] == "lo"
    assert routes[1]["destination"] == "2001:470:70c8:1::a"
    assert routes[1]["interface"] == "internal_0"


def test_parse_route_v6_handles_an_absent_device() -> None:
    line = ROUTE_V6.splitlines()[0].rsplit(None, 1)[0]
    routes = host_info_network.parse_route_v6(line + "\n")
    assert routes[0]["interface"] == ""


def test_parse_route_v6_rejects_garbage() -> None:
    with pytest.raises(ValueError, match="malformed ipv6 route line"):
        host_info_network.parse_route_v6("zz 80 gw 00 00 00 80200001\n")


def test_collect_interfaces_groups_addresses_and_routes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sys = tmp_path / "sys"
    proc = tmp_path / "proc"
    _net_tree(sys)
    _write(proc / "net/if_inet6", IF_INET6)
    _write(proc / "net/route", ROUTE_V4)
    _write(proc / "net/ipv6_route", ROUTE_V6)
    monkeypatch.setattr(host_info_network, "_ipv4_address_table", lambda: {"lo": FAKE_V4})
    interfaces = host_info_network.collect_interfaces(sys, proc)
    by_name = {interface["name"]: interface for interface in interfaces}
    assert set(by_name) == {"lo", "eth0", "internal_0"}
    lo = by_name["lo"]
    assert lo["operstate"] == "unknown"
    assert lo["mtu"] == 65536
    assert lo["statistics"] == {"rx_bytes": 12345, "tx_errors": 0}
    assert lo["addresses_ipv4"] == FAKE_V4
    assert lo["addresses_ipv6"][0]["address"] == "::1"
    assert lo["routes_ipv6"][0]["destination"] == "::1"
    assert lo["routes_ipv4"] == []
    internal = by_name["internal_0"]
    assert len(internal["routes_ipv4"]) == 2
    assert internal["routes_ipv6"][0]["destination"] == "2001:470:70c8:1::a"
    assert len(internal["addresses_ipv6"]) == 1
    eth = by_name["eth0"]
    assert eth["operstate"] == "up"
    assert eth["addresses_ipv6"] == []
    assert eth["routes_ipv4"] == []
    assert eth["routes_ipv6"] == []


def test_missing_kernel_tables_yield_empty_entries(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sys = tmp_path / "sys"
    proc = tmp_path / "proc"
    _net_tree(sys)
    monkeypatch.setattr(host_info_network, "_ipv4_address_table", lambda: {})
    interfaces = host_info_network.collect_interfaces(sys, proc)
    assert interfaces[0]["addresses_ipv6"] == []
    assert interfaces[0]["routes_ipv4"] == []
    assert interfaces[0]["routes_ipv6"] == []


def test_collecting_interfaces_probes_no_reachability(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Spec scenario: no connectivity probe is made — with the IPv4 helper
    faked, collecting every interface must not open a single socket."""
    sys = tmp_path / "sys"
    proc = tmp_path / "proc"
    _net_tree(sys)
    _write(proc / "net/route", ROUTE_V4)

    def no_sockets(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a socket was opened during collection")

    monkeypatch.setattr(host_info_network.socket, "socket", no_sockets)
    monkeypatch.setattr(host_info_network, "_ipv4_address_table", lambda: {})
    interfaces = host_info_network.collect_interfaces(sys, proc)
    assert len(interfaces) == 3


def _nlmsg(mtype: int, body: bytes) -> bytes:
    """One netlink message: the 16-byte header plus *body*."""
    return struct.pack("IHHII", 16 + len(body), mtype, 0, 1, 0) + body


def _ifaddr_body(family: int, prefixlen: int, index: int, attrs: list[tuple[int, bytes]]) -> bytes:
    """An ``ifaddrmsg`` plus its route attributes, 4-byte aligned."""
    msg = struct.pack("BBBBI", family, prefixlen, 0, 0, index)
    for rta_type, payload in attrs:
        rta = struct.pack("HH", 4 + len(payload), rta_type) + payload
        msg += rta + b"\x00" * ((-(4 + len(payload))) % 4)
    return msg


def test_parse_addr_dump_reads_every_address_of_one_interface() -> None:
    # The dump's whole purpose: both the primary and a secondary (alias)
    # address of one interface come back (design decision 9 lifted the
    # primary-only ioctl limit).
    chunk = (
        _nlmsg(20, _ifaddr_body(socket.AF_INET, 8, 7, [(2, socket.inet_aton("10.0.0.10"))]))
        + _nlmsg(20, _ifaddr_body(socket.AF_INET, 8, 7, [(1, socket.inet_aton("10.0.0.11"))]))
        + _nlmsg(3, b"")
    )
    assert host_info_network.parse_addr_dump([chunk]) == [
        (7, "10.0.0.10", 8),
        (7, "10.0.0.11", 8),
    ]


def test_parse_addr_dump_prefers_local_and_skips_non_ipv4() -> None:
    # On a pointopoint link IFA_ADDRESS is the peer — IFA_LOCAL is the
    # interface's own address; an AF_INET6 message is not this report's.
    chunk = (
        _nlmsg(
            20,
            _ifaddr_body(
                socket.AF_INET,
                24,
                3,
                [(1, socket.inet_aton("10.0.0.1")), (2, socket.inet_aton("10.0.0.2"))],
            ),
        )
        + _nlmsg(20, _ifaddr_body(socket.AF_INET6, 64, 3, [(1, b"\x00" * 16)]))
        + _nlmsg(3, b"")
    )
    assert host_info_network.parse_addr_dump([chunk]) == [(3, "10.0.0.2", 24)]


def test_parse_addr_dump_survives_garbage() -> None:
    # Malformed or truncated datagrams yield nothing rather than raising —
    # the table degrades; the section never fails on the parser.
    assert host_info_network.parse_addr_dump([b"\xff" * 64, b"", b"\x10\x00"]) == []


def test_a_dump_that_cannot_run_yields_no_addresses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse() -> list[bytes]:
        raise OSError("no netlink")

    monkeypatch.setattr(host_info_network, "_netlink_addr_dump", refuse)
    assert host_info_network._ipv4_address_table() == {}


def test_two_addresses_on_one_interface_are_both_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The wiring over the enumeration seam: a mocked table carrying two
    # addresses for one interface reports both.
    sys = tmp_path / "sys"
    proc = tmp_path / "proc"
    _net_tree(sys)
    two = [
        {"address": "10.0.0.10", "netmask": "255.0.0.0", "prefix_length": 8},
        {"address": "10.0.0.11", "netmask": "255.0.0.0", "prefix_length": 8},
    ]
    monkeypatch.setattr(host_info_network, "_ipv4_address_table", lambda: {"eth0": two})
    interfaces = host_info_network.collect_interfaces(sys, proc)
    eth = next(entry for entry in interfaces if entry["name"] == "eth0")
    assert eth["addresses_ipv4"] == two


def test_the_network_handler_reports_resolver_and_interfaces(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sys = tmp_path / "sys"
    proc = tmp_path / "proc"
    etc = tmp_path / "etc"
    _net_tree(sys)
    _write(proc / "net/route", ROUTE_V4)
    _write(etc / "resolv.conf", RESOLV)
    monkeypatch.setattr(host_info, "SYS", sys)
    monkeypatch.setattr(host_info, "PROC", proc)
    monkeypatch.setattr(host_info, "ETC", etc)
    monkeypatch.setattr(host_info_network, "_ipv4_address_table", lambda: {"lo": FAKE_V4})
    report = host_info.handle_get_network_info()
    assert report["resolver"]["status"] == "ok"
    assert report["resolver"]["value"]["nameservers"][0] == "2001:470:70c8:1::1"
    assert report["interfaces"]["status"] == "ok"
    assert len(report["interfaces"]["value"]) == 3
