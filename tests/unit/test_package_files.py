"""Unit tests for the package files tool handler (add-package-files-tool
task 4.1).

The handler is thin: it validates the page, runs the adapter through the
shared scan runner, and shapes the documented response. A fake adapter —
the ``portage_files.list_package_files`` module attribute replaced, the
``test_package_info`` pattern — pins both halves: the response shape clients
see, and the parameter forwarding (``runtime_paths``/``service_users``
reach the adapter as given, ``None`` becomes the empty tuple). The
real-Portage behaviour lives in ``tests/integration``.
"""

from __future__ import annotations

import json
from typing import Any

import anyio
import pytest

from mcp_gentoo import package_files, portage_files
from mcp_gentoo.portage_files import (
    EntryStatus,
    FileEntry,
    FilesStatus,
    PackageFilesResult,
)

PACKAGE = "dev-libs/libev"
CPV = "dev-libs/libev-4.33"


class FakeContext:
    """Stands in for the SDK ``Context``; records the progress reports."""

    def __init__(self) -> None:
        self.progress_calls: list[tuple[float, float | None, str | None]] = []

    async def report_progress(
        self, progress: float, total: float | None = None, message: str | None = None
    ) -> None:
        self.progress_calls.append((progress, total, message))


def never_scan(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("the scan must not run for invalid input")


class FakeFilesAdapter:
    """Stands in for ``portage_files.list_package_files``; records every
    call so the forwarding tests can pin the parameters."""

    def __init__(self, result: PackageFilesResult) -> None:
        self._result = result
        self.calls: list[tuple[str, tuple[str, ...], Any]] = []

    def __call__(
        self,
        atom: str,
        runtime_paths: tuple[str, ...] = (),
        service_users: Any = None,
        *,
        progress: Any = None,
        should_abort: Any = None,
        roots: Any = portage_files.RUNTIME_ROOTS,
    ) -> PackageFilesResult:
        self.calls.append((atom, tuple(runtime_paths), service_users))
        return self._result


def make_entry(
    cpv: str = CPV, path: str = "/usr/lib/libev.so.4.0.0", **overrides: Any
) -> FileEntry:
    """A complete FileEntry with sensible defaults; tests override fields."""
    fields: dict[str, Any] = dict(
        cpv=cpv,
        path=path,
        type="file",
        mode="-rw-r--r--",
        size=1024,
        owner="root",
        group="root",
        status=EntryStatus.INSTALLED,
        target=None,
    )
    fields.update(overrides)
    return FileEntry(**fields)


def make_result(entries: tuple[FileEntry, ...] = (), **overrides: Any) -> PackageFilesResult:
    """A complete found-result with sensible defaults; tests override."""
    fields: dict[str, Any] = dict(
        status=FilesStatus.FOUND,
        package=PACKAGE,
        reason=None,
        cpvs=(CPV,),
        entries=entries,
        total_size=sum(e.size or 0 for e in entries if e.type != "dir"),
        runtime_directories=(),
        service_users=(),
        warnings=(),
    )
    fields.update(overrides)
    return PackageFilesResult(**fields)


def call_handler(
    package: str = PACKAGE,
    runtime_paths: list[str] | None = None,
    service_users: list[str] | None = None,
    offset: int = 0,
    limit: int = package_files.DEFAULT_LIMIT,
) -> dict[str, Any]:
    return anyio.run(
        lambda: package_files.handle_list_package_files(
            package,
            runtime_paths,
            service_users,
            offset,
            limit,
            ctx=FakeContext(),
        )
    )


@pytest.fixture
def adapter(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Install a found-result fake; tests reach for ``.calls``."""
    fake = FakeFilesAdapter(
        make_result(
            (
                make_entry(),
                make_entry(path="/usr/lib", type="dir", mode="drwxr-xr-x", size=4096),
                make_entry(
                    path="/usr/lib/libev.so",
                    type="symlink",
                    mode="lrwxrwxrwx",
                    size=14,
                    status=EntryStatus.RUNTIME,
                    target="libev.so.4.0.0",
                ),
            )
        )
    )
    monkeypatch.setattr(portage_files, "list_package_files", fake)
    return fake


# --- the documented response shape ------------------------------------------


def test_the_found_response_carries_every_field(adapter: Any) -> None:
    payload = call_handler()
    assert payload == {
        "status": "found",
        "package": PACKAGE,
        "reason": None,
        "cpvs": [CPV],
        "service_users": [],
        "warnings": [],
        "files": [
            {
                "cpv": CPV,
                "path": "/usr/lib/libev.so.4.0.0",
                "type": "file",
                "mode": "-rw-r--r--",
                "size": 1024,
                "owner": "root",
                "group": "root",
                "status": "installed",
                "target": None,
            },
            {
                "cpv": CPV,
                "path": "/usr/lib",
                "type": "dir",
                "mode": "drwxr-xr-x",
                "size": 4096,
                "owner": "root",
                "group": "root",
                "status": "installed",
                "target": None,
            },
            {
                "cpv": CPV,
                "path": "/usr/lib/libev.so",
                "type": "symlink",
                "mode": "lrwxrwxrwx",
                "size": 14,
                "owner": "root",
                "group": "root",
                "status": "runtime",
                "target": "libev.so.4.0.0",
            },
        ],
        "runtime_directories": [],
        "total": 3,
        "total_size": 1038,
        "offset": 0,
        "limit": 512,
    }


def test_the_response_shape_is_json_compatible(adapter: Any) -> None:
    """The payload crosses the wire as JSON: every value is a JSON type."""
    payload = call_handler()
    assert json.loads(json.dumps(payload)) == payload


def test_pagination_slices_the_page_but_totals_stay_full(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The spec's 1200-file case: the default page carries 512 entries,
    ``total`` and ``total_size`` describe the full list (spec: the file
    list paginates and reports totals)."""
    entries = tuple(
        make_entry(path=f"/usr/share/file-{index:04d}", size=10) for index in range(1200)
    )
    fake = FakeFilesAdapter(make_result(entries, total_size=12000))
    monkeypatch.setattr(portage_files, "list_package_files", fake)
    payload = call_handler()
    assert len(payload["files"]) == 512
    assert payload["total"] == 1200
    assert payload["total_size"] == 12000
    # An explicit page slices from the offset.
    payload = call_handler(offset=1198, limit=512)
    assert len(payload["files"]) == 2
    assert payload["files"][0]["path"] == "/usr/share/file-1198"


def test_missing_entries_carry_null_facts(adapter: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeFilesAdapter(
        make_result(
            (
                make_entry(
                    path="/usr/gone",
                    mode=None,
                    size=None,
                    owner=None,
                    group=None,
                    status=EntryStatus.MISSING,
                ),
            )
        )
    )
    monkeypatch.setattr(portage_files, "list_package_files", fake)
    payload = call_handler()
    (entry,) = payload["files"]
    assert entry["status"] == "missing"
    assert (entry["mode"], entry["size"], entry["owner"], entry["group"]) == (None,) * 4
    assert payload["total_size"] == 0


# --- the error statuses ------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "reason_part"),
    [
        (FilesStatus.NOT_INSTALLED, "no installed version matches"),
        (FilesStatus.INVALID_ATOM, "not a valid package atom"),
        (FilesStatus.INVALID_RUNTIME_PATH, "not absolute"),
    ],
)
def test_error_statuses_carry_every_key_with_empty_lists(
    monkeypatch: pytest.MonkeyPatch, status: FilesStatus, reason_part: str
) -> None:
    """Every error response keeps the full shape: empty lists, zero totals,
    and the reason (query conventions: structured, never silent)."""
    fake = FakeFilesAdapter(
        make_result(status=status, reason=f"the reason: {reason_part}", cpvs=(), entries=())
    )
    monkeypatch.setattr(portage_files, "list_package_files", fake)
    payload = call_handler()
    assert payload["status"] == str(status)
    assert reason_part in payload["reason"]
    assert payload["files"] == []
    assert payload["total"] == 0
    assert payload["total_size"] == 0
    assert payload["runtime_directories"] == []
    assert payload["cpvs"] == []


def test_transparency_fields_pass_through(monkeypatch: pytest.MonkeyPatch) -> None:
    """The service users, the walked runtime directories, and any
    degradation warnings reach the client."""
    fake = FakeFilesAdapter(
        make_result(
            service_users=("ollama",),
            runtime_directories=("/var/lib/ollama",),
            warnings=("the systemctl query for ly@* failed",),
        )
    )
    monkeypatch.setattr(portage_files, "list_package_files", fake)
    payload = call_handler()
    assert payload["service_users"] == ["ollama"]
    assert payload["runtime_directories"] == ["/var/lib/ollama"]
    assert payload["warnings"] == ["the systemctl query for ly@* failed"]


# --- parameter forwarding and the page domain --------------------------------


def test_the_parameters_reach_the_adapter_as_given(adapter: Any) -> None:
    call_handler(runtime_paths=["/srv/state"], service_users=["ghost"], offset=2, limit=7)
    (call,) = adapter.calls
    assert call == (PACKAGE, ("/srv/state",), ["ghost"])


def test_omitted_parameters_become_empty_tuples(adapter: Any) -> None:
    call_handler()
    (call,) = adapter.calls
    assert call == (PACKAGE, (), None)


def test_bad_pagination_refuses_with_invalid_page_and_never_scans(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The refusal carries the tool's full shape — every key present, the
    page empty — and the scan never runs (query-conventions: argument
    misuse refuses with a status, never as an exception)."""
    monkeypatch.setattr(portage_files, "list_package_files", never_scan)
    negative = call_handler(offset=-1)
    assert negative["status"] == "invalid_page"
    assert "offset must be at least 0, got -1" in negative["reason"]
    assert negative["package"] == PACKAGE
    assert negative["files"] == []
    assert negative["total"] == 0
    zero = call_handler(limit=0)
    assert zero["status"] == "invalid_page"
    assert "limit must be at least 1, got 0" in zero["reason"]
    assert set(zero) == set(negative)


# --- the client-facing description (spec: verification guidance) -------------


def test_the_docstring_carries_the_verification_guidance() -> None:
    """The spec requires the tool description to tell the client that a
    ``runtime`` entry could belong to another package and how to check —
    the docstring is the description (the SDK takes it as-is). The phrase
    check normalises whitespace: the docstring wraps at 79 columns."""
    doc = " ".join((package_files.handle_list_package_files.__doc__ or "").split())
    assert "could belong to a different package" in doc
    assert "candidate packages" in doc
    assert "installed" in doc
