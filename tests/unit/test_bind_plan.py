"""Unit tests for ``mcp_gentoo.bind_plan`` (wildcard-bind-addresses 3.1).

The enumeration runs against the live host's ``lo`` — a superset assertion,
not exact equality: loopback may carry more addresses than the two the
suite names. The filters are pure and tested with synthetic addresses; the
parse tests pin the fixed order of design decision 1.
"""

from __future__ import annotations

import pytest

from mcp_gentoo.bind_plan import (
    enumerate_interface_addresses,
    is_bindable_address,
    parse_bind_host,
)

# --- the live host: lo enumerates, loopback included --------------------------------


def test_lo_enumerates_including_loopback() -> None:
    """``lo`` enumerates including ``127.0.0.1`` and ``::1`` — the IPv6
    loopback stays in the filter so the interface binds symmetrically with
    its IPv4 side (design decision 3). Superset, not exact equality: lo may
    carry more (127.0.0.53 and friends)."""
    addresses = enumerate_interface_addresses("lo")
    assert {"127.0.0.1", "::1"} <= set(addresses)


# --- the filters are pure -------------------------------------------------------------


@pytest.mark.parametrize(
    ("address", "kept"),
    [
        ("2001:db8::1", True),  # global unicast (2000::/3)
        ("2001:470:70c8:1::a", True),  # the verified host's real global
        ("fd00::1", True),  # unique local (fc00::/7)
        ("::1", True),  # loopback — symmetric with 127.0.0.0/8
        ("fe80::1", False),  # link-local — never bound
        ("fe80::aaa1:59ff:fe88:94e3", False),  # the verified host's real one
        ("10.0.0.16", True),  # IPv4: every address except APIPA
        ("127.0.0.1", True),
        ("192.168.245.15", True),  # the VM's SLIRP address
        ("169.254.10.10", False),  # APIPA link-local — never bound
    ],
)
def test_filter_keeps_routable_and_drops_link_local(address: str, kept: bool) -> None:
    assert is_bindable_address(address) is kept


# --- parse: the fixed order of design decision 1 ----------------------------------------


@pytest.mark.parametrize(
    ("host", "kind"),
    [
        ("all", "dual"),
        ("0.0.0.0", "v4-wildcard"),
        ("::", "v6-wildcard"),
        ("localhost", "single"),
        ("127.0.0.1", "single"),
        ("2001:db8::1", "single"),
    ],
)
def test_parse_magic_words_and_literals(host: str, kind: str) -> None:
    plan = parse_bind_host(host)
    assert plan.kind == kind
    assert plan.host == host
    assert plan.addresses == ()


@pytest.mark.parametrize("host", ["ALL", "All", "LOCALHOST"])
def test_magic_words_match_case_sensitively(host: str) -> None:
    """The reserved words are exact and case-sensitive — ``ALL`` is no
    magic word, and no interface name can shadow one."""
    with pytest.raises(ValueError, match="must be"):
        parse_bind_host(host)


@pytest.mark.parametrize("host", ["example.com", "*", "server.local", "nosuchif0"])
def test_parse_refuses_what_is_not_in_the_vocabulary(host: str) -> None:
    """The catch-all refusal names the whole vocabulary."""
    with pytest.raises(ValueError, match=r"must be 'localhost', a specific IP address"):
        parse_bind_host(host)


def test_parse_refuses_scope_ids() -> None:
    with pytest.raises(ValueError, match="scope id"):
        parse_bind_host("::1%lo")


@pytest.mark.parametrize("host", ["::0", "0:0:0:0:0:0:0:0", "::0.0.0.0"])
def test_parse_refuses_unspecified_address_spellings(host: str) -> None:
    """Alternative spellings of the unspecified address parse as ``::`` —
    they are not specific unicast addresses, and the wildcard binds are
    reachable only through the exact magic words (ADR 0038)."""
    with pytest.raises(ValueError, match="unspecified address"):
        parse_bind_host(host)


def test_parse_interface_expands_the_machine_addresses() -> None:
    plan = parse_bind_host("lo")
    assert plan.kind == "interface"
    assert plan.host == "lo"
    assert {"127.0.0.1", "::1"} <= set(plan.addresses)


def test_zero_bindable_interface_fails_naming_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """An interface that exists but yields zero bindable addresses fails
    startup: a service that listens nowhere while reporting success is
    worse than a loud failure (design decision 3)."""
    monkeypatch.setattr("mcp_gentoo.bind_plan.enumerate_interface_addresses", lambda name: ())
    with pytest.raises(ValueError, match="no bindable address"):
        parse_bind_host("lo")
