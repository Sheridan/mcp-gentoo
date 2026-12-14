"""Unit tests for the startup compatibility gate (``portage_compat``).

The gate is exercised against a fake ``portage`` module tree injected via
``sys.modules`` — the fake is synthesized from the manifest itself, so no
real Portage is required and a new manifest entry is covered automatically
(design decision 6 of ``add-portage-compat-gate``; the project's unit tests
never require Portage). Negative tests mutate the built tree — a removed
keyword, a missing member, a garbage signature — and assert both the
discrepancy and the report wording, which makes the spec's "clear reason"
requirement executable.
"""

from __future__ import annotations

import inspect
import sys
import types
from typing import Any

import pytest

from mcp_gentoo.portage_compat import (
    MANIFEST,
    VERIFIED_PORTAGE_VERSION,
    ContractEntry,
    Discrepancy,
    EntryKind,
    check,
    host_portage_version,
    render_report,
    run_gate,
    warn_if_drift,
)

# --- fake Portage synthesis ---------------------------------------------------


def _signature(
    positionals: int,
    keywords: tuple[str, ...],
    *,
    with_self: bool = False,
    keyword_only: tuple[str, ...] = (),
) -> inspect.Signature:
    """A signature with exactly the contract's parameters (all defaulted)."""
    params: list[inspect.Parameter] = []
    if with_self:
        params.append(inspect.Parameter("self", inspect.Parameter.POSITIONAL_OR_KEYWORD))
    params += [
        inspect.Parameter(f"p{i}", inspect.Parameter.POSITIONAL_OR_KEYWORD, default=None)
        for i in range(positionals)
    ]
    params += [
        inspect.Parameter(k, inspect.Parameter.POSITIONAL_OR_KEYWORD, default=None)
        for k in keywords
    ]
    params += [
        inspect.Parameter(k, inspect.Parameter.KEYWORD_ONLY, default=None) for k in keyword_only
    ]
    return inspect.Signature(params)


class Synth:
    """A callable stand-in carrying an explicit ``__signature__``.

    ``inspect.signature`` honours the ``__signature__`` attribute, so the
    gate sees exactly the parameters a test declares. ``raises`` turns the
    call into a failure (the settings-probe fault injection).
    """

    def __init__(self, signature: inspect.Signature | None = None, *, result: Any = None) -> None:
        if signature is not None:
            self.__signature__ = signature
        self.result = result
        self.raises: BaseException | None = None

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        if self.raises is not None:
            raise self.raises
        return self.result


def _contract_signature(
    entries: list[ContractEntry], *, with_self: bool = False
) -> inspect.Signature:
    positionals = max((e.positional for e in entries), default=0)
    keywords = tuple(sorted({k for e in entries for k in e.keywords}))
    return _signature(positionals, keywords, with_self=with_self)


def _build_settings_fake() -> Any:
    """The settings snapshot: every ``SETTINGS_MEMBER`` attribute, chains included."""
    settings = Synth()
    for entry in MANIFEST:
        if entry.kind is not EntryKind.SETTINGS_MEMBER or entry.member is None:
            continue
        target = settings
        steps = entry.member.split(".")
        for step in steps[:-1]:
            nxt = getattr(target, step, None)
            if not isinstance(nxt, Synth):
                nxt = Synth()
                setattr(target, step, nxt)
            target = nxt
        setattr(target, steps[-1], Synth())
    return settings


def _symbol_object(entries: list[ContractEntry], settings: Any) -> Any:
    """The object one symbol group resolves to in the fake tree."""
    if all(e.kind is EntryKind.IMPORT for e in entries):
        return object()
    callable_entries = [e for e in entries if e.kind is EntryKind.CALLABLE]
    settings_backed = any(e.kind is EntryKind.SETTINGS_MEMBER for e in entries)
    sig = _contract_signature(callable_entries) if callable_entries else None
    obj: Any = Synth(sig, result=settings if settings_backed else None)
    for entry in entries:
        if entry.kind is not EntryKind.CLASS_MEMBER or entry.member is None:
            continue
        if entry.keywords or entry.positional:
            setattr(obj, entry.member, Synth(_contract_signature([entry], with_self=True)))
        else:
            setattr(obj, entry.member, object())
    return obj


def build_fake_portage(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Inject a fake ``portage`` tree satisfying every enforced manifest entry.

    Returns the settings snapshot the fake ``portage.config`` hands out, so
    tests can mutate instance attributes.
    """
    modules: dict[str, types.ModuleType] = {}

    def _module(name: str) -> types.ModuleType:
        if name not in modules:
            mod = types.ModuleType(name)
            mod.__path__ = []  # keep the import machinery off the filesystem
            modules[name] = mod
            monkeypatch.setitem(sys.modules, name, mod)
            parent_name, _, child = name.rpartition(".")
            if parent_name:
                setattr(_module(parent_name), child, mod)
        return modules[name]

    _module("portage").VERSION = "3.0.0-fake"

    settings = _build_settings_fake()
    groups: dict[str, list[ContractEntry]] = {}
    for entry in MANIFEST:
        if entry.kind is not EntryKind.INSTANCE_MEMBER:
            groups.setdefault(entry.symbol, []).append(entry)
    for symbol, entries in groups.items():
        parent_name, _, attr_name = symbol.rpartition(".")
        if not parent_name:
            continue  # "portage" itself — already created above
        setattr(_module(parent_name), attr_name, _symbol_object(entries, settings))
    return settings


# --- manifest hygiene (task 1.1) -----------------------------------------------


def test_manifest_entries_are_well_formed() -> None:
    """Every entry carries its report fields; member kinds name their member."""
    seen: set[tuple[str, str, str | None]] = set()
    for entry in MANIFEST:
        assert entry.purpose.strip(), entry.symbol
        assert entry.used_in.strip(), entry.symbol
        key = (entry.symbol, str(entry.kind), entry.member)
        assert key not in seen, f"duplicate entry: {key}"
        seen.add(key)
        if entry.kind in (EntryKind.CLASS_MEMBER, EntryKind.SETTINGS_MEMBER):
            assert entry.member, entry.symbol
        assert entry.kind is not EntryKind.INSTANCE_MEMBER or entry.member is None


# --- the positive axis ----------------------------------------------------------


def test_conforming_portage_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    build_fake_portage(monkeypatch)
    assert check() == []


def test_run_gate_passes_on_conforming_portage(monkeypatch: pytest.MonkeyPatch) -> None:
    build_fake_portage(monkeypatch)
    assert run_gate() == (True, "")


def test_host_version_reads_the_package(monkeypatch: pytest.MonkeyPatch) -> None:
    build_fake_portage(monkeypatch)
    assert host_portage_version() == "3.0.0-fake"


def test_host_version_unknown_when_portage_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "portage", None)  # a None entry raises ImportError
    assert host_portage_version() == "unknown"


# --- the negative axis -----------------------------------------------------------


def test_removed_keyword_parameter_is_one_discrepancy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The trap-7 drift: vardbapi loses its `settings` keyword. Members keep
    # their shapes, so exactly one discrepancy remains.
    build_fake_portage(monkeypatch)
    vardb = sys.modules["portage.dbapi.vartree"].vardbapi
    vardb.__signature__ = _signature(0, ())

    found = check()

    assert len(found) == 1
    assert found[0].symbol == "portage.dbapi.vartree.vardbapi"
    assert "'settings'" in found[0].observed
    assert found[0].trap == "trap 1, trap 7"


def test_removed_class_member_is_one_discrepancy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    build_fake_portage(monkeypatch)
    portdb = sys.modules["portage.dbapi.porttree"].portdbapi
    delattr(portdb, "xmatch")

    found = check()

    assert len(found) == 1
    assert "xmatch" in found[0].observed
    assert found[0].expected.endswith("'xmatch'")


def test_missing_settings_member_is_one_discrepancy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = build_fake_portage(monkeypatch)
    delattr(settings, "_getKeywords")

    found = check()

    assert len(found) == 1
    assert found[0].symbol == "portage.config"
    assert "_getKeywords" in found[0].observed


def test_missing_nested_settings_member_is_one_discrepancy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = build_fake_portage(monkeypatch)
    delattr(settings._keywords_manager, "getPKeywords")

    found = check()

    assert len(found) == 1
    assert "getPKeywords" in found[0].observed


def test_renamed_symbol_reports_both_shapes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The whole portdbapi group disappears — every entry naming it fails.
    build_fake_portage(monkeypatch)
    delattr(sys.modules["portage.dbapi.porttree"], "portdbapi")

    found = check()

    assert found, "the vanished class must produce discrepancies"
    assert all("portdbapi" in d.symbol for d in found)
    # The resolver's absence message names the module and the attribute —
    # a verified fact, not a "could not verify".
    assert all("exposes 'portdbapi'" in d.observed for d in found)


def test_positional_shortfall_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    build_fake_portage(monkeypatch)
    cp_list = sys.modules["portage.dbapi.porttree"].portdbapi.cp_list
    cp_list.__signature__ = _signature(0, (), with_self=True, keyword_only=("mytree",))

    found = check()

    assert len(found) == 1
    assert "positional" in found[0].observed


# --- the resilience axis: the gate never crashes ---------------------------------


def test_uninspectable_signature_becomes_a_discrepancy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    build_fake_portage(monkeypatch)
    sys.modules["portage.versions"].cpv_sort_key.__signature__ = object()

    found = check()

    assert len(found) == 1
    assert found[0].symbol == "portage.versions.cpv_sort_key"
    assert found[0].observed.startswith("could not verify:")


def test_hostile_module_becomes_a_discrepancy(monkeypatch: pytest.MonkeyPatch) -> None:
    # A module whose attribute lookup itself raises must not take the gate
    # down: both locks entries are recorded as "could not verify".
    build_fake_portage(monkeypatch)
    locks = sys.modules["portage.locks"]
    delattr(locks, "lockfile")
    delattr(locks, "unlockfile")

    def _boom(name: str) -> Any:
        raise RuntimeError("hostile module")

    locks.__getattr__ = _boom  # type: ignore[method-assign]

    found = check()

    assert len(found) == 2
    assert all(d.observed.startswith("could not verify:") for d in found)
    assert {d.symbol for d in found} == {"portage.locks.lockfile", "portage.locks.unlockfile"}


def test_drifting_settings_probe_is_one_discrepancy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A drift-class probe failure means the API moved under the gate's
    # feet: the service cannot work, and it refuses the start — once, with
    # the reason, not per member.
    settings = build_fake_portage(monkeypatch)
    config = sys.modules["portage"].config
    config.raises = TypeError("portage.config moved")
    del settings  # the snapshot is unreachable now; the probe is the story

    found = check()

    assert len(found) == 1
    assert found[0].symbol == "portage.config (settings probe)"
    assert "could not verify" in found[0].observed
    assert "portage.config moved" in found[0].observed


def test_host_configuration_probe_error_warns_and_passes(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # A host-configuration error — the integration suite's isolated roots
    # carry make.conf files that will not parse — is not API movement: the
    # tier goes visibly unchecked instead of blocking the start (the
    # service has always met such hosts per call, as tool errors).
    settings = build_fake_portage(monkeypatch)
    config = sys.modules["portage"].config
    config.raises = ValueError("make.conf: source line points at a missing file")
    del settings

    with caplog.at_level("WARNING", logger="mcp_gentoo.portage_compat"):
        found = check()

    assert found == []
    assert "host-configuration error, not API drift" in caplog.text
    assert "settings instance attributes could not be verified" in caplog.text


# --- the report (task 1.4) -------------------------------------------------------


def _discrepancy(**overrides: Any) -> Discrepancy:
    fields: dict[str, Any] = {
        "symbol": "portage.dbapi.vartree.vardbapi",
        "expected": "callable, keyword parameter(s): 'settings'",
        "observed": "keyword parameter 'settings' not found; signature (categories=None)",
        "purpose": "the installed database every package read opens",
        "used_in": "portage_read._build_vardb, portage_files._build_vardb",
        "trap": "trap 1, trap 7",
    }
    fields.update(overrides)
    return Discrepancy(**fields)


def test_report_carries_every_required_field() -> None:
    text = render_report([_discrepancy()], "3.1.5")

    assert "1 discrepancy " in text  # singular
    assert "[1] portage.dbapi.vartree.vardbapi" in text
    assert "expected: callable, keyword parameter(s): 'settings'" in text
    assert "observed: keyword parameter 'settings' not found" in text
    assert "affects:  the installed database every package read opens" in text
    assert "used in:  portage_read._build_vardb" in text
    assert "trap:     trap 1, trap 7" in text
    assert "Host Portage: 3.1.5" in text
    assert f"Contracts verified against: {VERIFIED_PORTAGE_VERSION}" in text
    assert "emerge --sync && emerge -u sys-apps/portage" in text
    assert "portage_compat.py" in text


def test_report_counts_plural_and_numbers_every_entry() -> None:
    text = render_report([_discrepancy(), _discrepancy(symbol="portage.dep.Atom")], "3.1.5")

    assert "2 discrepancies" in text
    assert "[1]" in text and "[2]" in text


def test_report_omits_the_trap_line_when_absent() -> None:
    text = render_report([_discrepancy(trap=None)], "3.1.5")

    assert "trap:" not in text


def test_run_gate_failure_carries_the_report(monkeypatch: pytest.MonkeyPatch) -> None:
    build_fake_portage(monkeypatch)
    sys.modules["portage.dbapi.vartree"].vardbapi.__signature__ = _signature(0, ())

    ok, report = run_gate()

    assert not ok
    assert "FAILED" in report
    assert "Host Portage: 3.0.0-fake" in report


# --- the drift classifier (layer 2's helper) --------------------------------------


@pytest.mark.parametrize(
    "exc", [NameError("x"), AttributeError("x"), TypeError("x"), ImportError("x")]
)
def test_warn_if_drift_logs_drift_exceptions(exc: BaseException, caplog: Any) -> None:
    with caplog.at_level("WARNING"):
        assert warn_if_drift(exc, "portage_read._build_portdb") is True
    assert "portage API drift suspected" in caplog.text
    assert "portage_read._build_portdb" in caplog.text
    assert type(exc).__name__ in caplog.text


@pytest.mark.parametrize(
    "exc",
    [
        ValueError("bad data"),
        OSError("gone"),
        KeyError("nope"),
        type("PortageKeyError", (Exception,), {})("broken ebuild"),
    ],
)
def test_warn_if_drift_stays_quiet_for_data_errors(exc: BaseException, caplog: Any) -> None:
    with caplog.at_level("WARNING"):
        assert warn_if_drift(exc, "ctx") is False
    assert caplog.text == ""
