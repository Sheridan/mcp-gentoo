"""Integration: the compatibility gate against the VM's real Portage.

The unit suite verifies the gate's mechanics on a fake ``portage`` tree;
this is the real-Portage half of the split (design decision 6 of
``add-portage-compat-gate``): the shipped call-contract manifest must
match the Portage the integration environment actually runs, so
``make qemu_test`` fails — with the full discrepancy report — the day a
VM image's Portage drifts away from the surface the code was verified
against.

Run inside the QEMU VM via ``make qemu_test`` (the suite needs a real
Gentoo system, per the Makefile); on the target host ``uv run pytest
tests/integration/test_portage_compat.py`` answers the same question.
"""

from __future__ import annotations

from mcp_gentoo import portage_compat


def test_installed_portage_satisfies_the_manifest() -> None:
    """The gate passes on the environment's Portage: zero discrepancies.

    The failure message is the gate's own report — symbol, expected
    contract, observed state, affected capability, both versions, and the
    remediation hint — so the failure tells the adapting developer exactly
    what moved.
    """
    discrepancies = portage_compat.check()
    assert not discrepancies, portage_compat.render_report(
        discrepancies, portage_compat.host_portage_version()
    )


def test_gate_entry_point_agrees_on_the_host() -> None:
    """``run_gate`` — the server's and doctor's single entry point — passes.

    The same verdict through the entry point the startup sequence calls, so
    a green suite means the service would start on this Portage.
    """
    compatible, report = portage_compat.run_gate()
    assert compatible, report
