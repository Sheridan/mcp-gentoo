"""Unit tests for ``tools/check_env.py``.

The Portage import is stubbed throughout, so these tests pass on any machine,
Gentoo or not (task 3.2). ``tools/`` is not an installed package, so the
module under test is loaded from its file path.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import pytest

CHECK_ENV_PATH = Path(__file__).resolve().parents[2] / "tools" / "check_env.py"


def load_check_env() -> types.ModuleType:
    """Load ``tools/check_env.py`` by path.

    The module is registered in ``sys.modules`` before execution: its
    ``@dataclass`` resolves string annotations through the module namespace,
    which requires the entry to exist.
    """
    spec = importlib.util.spec_from_file_location("check_env", CHECK_ENV_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def check_env() -> types.ModuleType:
    return load_check_env()


def make_stub_const(base: Path, bin_path: Path, global_config: Path) -> types.ModuleType:
    """Build a fake ``portage.const`` exposing the three path constants."""
    stub = types.ModuleType("portage.const")
    stub.PORTAGE_BASE_PATH = str(base)
    stub.PORTAGE_BIN_PATH = str(bin_path)
    stub.GLOBAL_CONFIG_PATH = str(global_config)
    return stub


def make_dirs(*paths: Path) -> None:
    for path in paths:
        path.mkdir(parents=True, exist_ok=True)


def test_valid_environment_passes(check_env: types.ModuleType, tmp_path: Path) -> None:
    base = tmp_path / "usr" / "lib" / "portage"
    bin_path = base / "python3.14"
    global_config = tmp_path / "usr" / "share" / "portage" / "config"
    make_dirs(base, bin_path, global_config)

    results = check_env.check_paths(make_stub_const(base, bin_path, global_config))

    assert len(results) == 3
    assert all(result.passed for result in results), results


def test_path_inside_venv_fails(
    check_env: types.ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Simulate a PyPI-installed portage: its paths resolve under the venv.
    venv = tmp_path / "venv"
    fake_base = venv / "lib" / "portage"
    make_dirs(fake_base)
    monkeypatch.setattr(sys, "prefix", str(venv))
    monkeypatch.setattr(sys, "base_prefix", str(tmp_path / "python"))

    results = check_env.check_paths(make_stub_const(fake_base, fake_base, fake_base))

    base_result = next(result for result in results if result.name == "PORTAGE_BASE_PATH")
    assert not base_result.passed
    assert "virtual environment" in base_result.message


def test_missing_directory_fails(check_env: types.ModuleType, tmp_path: Path) -> None:
    stub = make_stub_const(tmp_path / "nope", tmp_path / "nope", tmp_path)

    results = check_env.check_paths(stub)

    assert [result.name for result in results if not result.passed] == [
        "PORTAGE_BASE_PATH",
        "PORTAGE_BIN_PATH",
    ]


def test_missing_global_config_fails(check_env: types.ModuleType, tmp_path: Path) -> None:
    base = tmp_path / "base"
    bin_path = tmp_path / "bin"
    make_dirs(base, bin_path)
    stub = make_stub_const(base, bin_path, tmp_path / "absent")

    results = check_env.check_paths(stub)

    failed = [result.name for result in results if not result.passed]
    assert failed == ["GLOBAL_CONFIG_PATH"]


def test_unset_constant_fails(check_env: types.ModuleType, tmp_path: Path) -> None:
    stub = make_stub_const(tmp_path, tmp_path, tmp_path)
    del stub.PORTAGE_BIN_PATH  # type: ignore[attr-defined]

    results = check_env.check_paths(stub)

    bin_result = next(result for result in results if result.name == "PORTAGE_BIN_PATH")
    assert not bin_result.passed
    assert "not set" in bin_result.message


def test_system_python_skips_inside_check(
    check_env: types.ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Outside a venv, prefix == base_prefix, so paths under the prefix (e.g.
    # /usr/lib/portage under /usr) are legitimate and must not be rejected.
    base = tmp_path / "portage"
    make_dirs(base)
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    monkeypatch.setattr(sys, "base_prefix", str(tmp_path))

    results = check_env.check_paths(make_stub_const(base, base, base))

    assert all(result.passed for result in results), results


def test_unimportable_portage_reports_hint(
    check_env: types.ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A None entry in sys.modules makes `import portage` raise ImportError.
    monkeypatch.setitem(sys.modules, "portage", None)

    assert check_env.main() == 1

    out = capsys.readouterr().out
    assert "FAIL import portage" in out
    assert "--system-site-packages" in out


def test_main_passes_with_stubbed_portage(
    check_env: types.ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    base = tmp_path / "base"
    bin_path = tmp_path / "bin"
    global_config = tmp_path / "config"
    make_dirs(base, bin_path, global_config)

    portage_pkg = types.ModuleType("portage")
    const = make_stub_const(base, bin_path, global_config)
    portage_pkg.const = const
    monkeypatch.setitem(sys.modules, "portage", portage_pkg)
    monkeypatch.setitem(sys.modules, "portage.const", const)

    assert check_env.main() == 0

    out = capsys.readouterr().out
    assert "Environment OK" in out
