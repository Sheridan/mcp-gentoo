"""Unit tests for the package information tool handler (extend-package-inspection
task 4.1).

The handler is thin: it delegates to ``portage_read.inspect_package`` and,
for a found result, to ``portage_sets.list_sets_containing``, and shapes the
documented response. Fake adapters — stand-ins injected over the module
attributes the handlers call — pin both halves: the response shape clients
see, and the composition rule that membership resolves only for a found
result (the expensive half never runs for an unknown atom). The real-Portage
behaviour lives in ``tests/integration``; the boundary audit in
``test_portage_boundary.py`` keeps this module free of ``portage`` imports.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from mcp_gentoo import package_info, portage_read, portage_sets
from mcp_gentoo.portage_read import InspectionResult, InspectionStatus, PackageInfo, VersionInfo

PACKAGE = "dev-libs/libev"
CPV = "dev-libs/libev-4.33"
REVISION = "8f2b6a8083e321b14df7374cc4a7e02d1ede1fd4"


def make_version(**overrides: Any) -> VersionInfo:
    """A complete VersionInfo with sensible defaults; tests override fields."""
    fields: dict[str, Any] = dict(
        cpv=CPV,
        description="event loop library",
        architectures=("amd64",),
        configured_keywords=(),
        effective_keywords=(),
        envs=(),
        available_use_flags=("static",),
        enabled_use_flags=("static",),
        disabled_use_flags=(),
        installed=True,
        masked=False,
        masking_reasons=(),
        repositories=("gentoo",),
        license="BSD-2",
        homepage="http://software.tar.hep.dk/libev/",
        slot="0",
        live=False,
        restricted=(),
        required_use="",
        src_uri="mirror://gentoo/distfiles/libev-4.33.tar.gz",
        installed_from="gentoo",
        installed_use=("static", "abi_x86_64", "elibc_glibc"),
        installed_at="2022-03-20T10:07:38Z",
        repo_revision={"gentoo": REVISION},
        inherited=("toolchain-funcs",),
    )
    fields.update(overrides)
    return VersionInfo(**fields)


class FakeInspectAdapter:
    """Stands in for ``portage_read.inspect_package``; records every call."""

    def __init__(self, result: InspectionResult) -> None:
        self._result = result
        self.calls: list[tuple[str, str | None]] = []

    def __call__(self, atom: str, version: str | None = None) -> InspectionResult:
        self.calls.append((atom, version))
        return self._result


class FakeSetsAdapter:
    """Stands in for ``portage_sets.list_sets_containing``; records every call."""

    def __init__(self, names: tuple[str, ...]) -> None:
        self._names = names
        self.calls: list[str] = []

    def __call__(self, package: str) -> tuple[str, ...]:
        self.calls.append(package)
        return self._names


@pytest.fixture
def adapters(monkeypatch: pytest.MonkeyPatch) -> tuple[FakeInspectAdapter, FakeSetsAdapter]:
    """Install found-result fakes on both adapters; tests reach for ``.calls``."""
    inspect_fake = FakeInspectAdapter(
        InspectionResult(
            status=InspectionStatus.FOUND,
            package=PackageInfo(package=PACKAGE, versions=(make_version(),)),
        )
    )
    sets_fake = FakeSetsAdapter(("world",))
    monkeypatch.setattr(portage_read, "inspect_package", inspect_fake)
    monkeypatch.setattr(portage_sets, "list_sets_containing", sets_fake)
    return inspect_fake, sets_fake


# --- task 4.1: the documented response shape --------------------------------------


def test_the_found_response_carries_every_field(adapters: Any) -> None:
    """The full contract: the request echoed back, the package-level sets,
    and one version entry with all twenty-five fields."""
    payload = package_info.handle_inspect_package(PACKAGE)
    assert payload == {
        "status": "found",
        "reason": None,
        "package": PACKAGE,
        "version": None,
        "sets": ["world"],
        "versions": [
            {
                "cpv": CPV,
                "description": "event loop library",
                "architectures": ["amd64"],
                "configured_keywords": [],
                "effective_keywords": [],
                "envs": [],
                "available_use_flags": ["static"],
                "enabled_use_flags": ["static"],
                "disabled_use_flags": [],
                "installed": True,
                "masked": False,
                "masking_reasons": [],
                "repositories": ["gentoo"],
                "license": "BSD-2",
                "homepage": "http://software.tar.hep.dk/libev/",
                "slot": "0",
                "live": False,
                "restricted": [],
                "required_use": "",
                "src_uri": "mirror://gentoo/distfiles/libev-4.33.tar.gz",
                "installed_from": "gentoo",
                "installed_use": ["static", "abi_x86_64", "elibc_glibc"],
                "installed_at": "2022-03-20T10:07:38Z",
                "repo_revision": {"gentoo": REVISION},
                "inherited": ["toolchain-funcs"],
            }
        ],
    }


def test_the_response_shape_is_json_compatible(adapters: Any) -> None:
    """The payload crosses the wire as JSON: every value is a JSON type."""
    payload = package_info.handle_inspect_package(PACKAGE)
    assert json.loads(json.dumps(payload)) == payload


def test_the_masking_reasons_travel_with_the_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """``masking_reasons`` rides the version entry beside ``masked``: the
    phrased reasons and the boolean agree by construction
    (add-package-masking task 4.1)."""
    masked_version = make_version(masked=True, masking_reasons=("package.mask",))
    monkeypatch.setattr(
        portage_read,
        "inspect_package",
        lambda atom, version=None: InspectionResult(
            status=InspectionStatus.FOUND,
            package=PackageInfo(package=PACKAGE, versions=(masked_version,)),
        ),
    )
    monkeypatch.setattr(portage_sets, "list_sets_containing", lambda package: ())
    payload = package_info.handle_inspect_package(PACKAGE)
    entry = payload["versions"][0]
    assert entry["masked"] is True
    assert entry["masking_reasons"] == ["package.mask"]


@pytest.mark.parametrize(
    "status",
    [InspectionStatus.PACKAGE_NOT_FOUND, InspectionStatus.VERSION_NOT_FOUND],
)
def test_a_not_found_result_carries_empty_sets_and_never_resolves_membership(
    monkeypatch: pytest.MonkeyPatch, status: InspectionStatus
) -> None:
    """Spec + design decision 1: a not-found result keeps its shape with
    ``sets`` present and empty; the membership lookup — the expensive,
    side-effect-guarded half — never runs for a package the tree does not
    carry."""
    monkeypatch.setattr(
        portage_read,
        "inspect_package",
        lambda atom, version=None: InspectionResult(status=status, package=None),
    )
    calls: list[str] = []

    def record(package: str) -> tuple[str, ...]:
        calls.append(package)
        return ("never",)

    monkeypatch.setattr(portage_sets, "list_sets_containing", record)
    payload = package_info.handle_inspect_package("cat/no-such-thing")
    assert payload["status"] == str(status)
    assert payload["sets"] == []
    assert payload["versions"] == []
    assert calls == []


def test_a_form_portage_rejects_is_reported_invalid_atom(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """query-conventions: a bare category or a name glob is refused with
    ``invalid_atom`` and a reason naming the accepted forms — never silently
    widened, never confused with ``package_not_found``. The validator is the
    seam: the facade answers before any Portage read (design decision 7)."""
    monkeypatch.setattr(portage_read, "is_valid_atom", lambda atom: False)
    for form in ("dev-libs", "dev-libs/*"):
        payload = package_info.handle_inspect_package(form)
        assert payload["status"] == "invalid_atom", form
        assert "accepted forms" in payload["reason"]
        assert payload["versions"] == []
        assert payload["sets"] == []


def test_a_named_version_reaches_the_adapter_and_membership_resolves_once(
    adapters: Any,
) -> None:
    inspect_fake, sets_fake = adapters
    payload = package_info.handle_inspect_package(PACKAGE, "4.33")
    assert inspect_fake.calls == [(PACKAGE, "4.33")]
    assert sets_fake.calls == [PACKAGE]
    assert payload["version"] == "4.33"


def test_null_installation_facts_pass_through_for_a_non_installed_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Spec: the installation facts are null for a version that is not
    installed — the field is present, the value is null, the entry stands."""
    non_installed = make_version(
        installed=False,
        installed_from=None,
        installed_use=None,
        installed_at=None,
        repo_revision=None,
        inherited=None,
    )
    monkeypatch.setattr(
        portage_read,
        "inspect_package",
        lambda atom, _version=None: InspectionResult(
            status=InspectionStatus.FOUND,
            package=PackageInfo(package=PACKAGE, versions=(non_installed,)),
        ),
    )
    monkeypatch.setattr(portage_sets, "list_sets_containing", lambda package: ())
    payload = package_info.handle_inspect_package(PACKAGE)
    entry = payload["versions"][0]
    assert entry["installed"] is False
    for field in ("installed_from", "installed_use", "installed_at", "repo_revision", "inherited"):
        assert entry[field] is None, field
    assert json.loads(json.dumps(payload)) == payload


def test_the_empty_sets_of_a_package_in_no_whitelisted_set_pass_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An empty membership list is a definitive outcome, not an absence."""
    monkeypatch.setattr(
        portage_read,
        "inspect_package",
        lambda atom, version=None: InspectionResult(
            status=InspectionStatus.FOUND,
            package=PackageInfo(package=PACKAGE, versions=(make_version(),)),
        ),
    )
    monkeypatch.setattr(portage_sets, "list_sets_containing", lambda package: ())
    payload = package_info.handle_inspect_package(PACKAGE)
    assert payload["sets"] == []
