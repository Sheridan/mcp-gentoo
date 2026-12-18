"""Unit tests for the ``mcp-gentoo-server`` entry point's startup sequence.

The subject is the compatibility gate (add-portage-compat-gate, ADR 0023):
an incompatible host Portage must refuse the start with the full report on
stderr, exit 1, and touch no host state — the gate runs before the journal,
the protection rules, and the server. The Portage surface is the fake tree
``test_portage_compat`` builds and injects via ``sys.modules``, and every
collaborator ``main()`` would configure or serve with is monkeypatched, so
no socket binds and no test requires a real Portage.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest
from conftest import COMPLETE_CONFIG_BODY
from test_portage_compat import build_fake_portage

import mcp_gentoo.__main__ as main_module
from mcp_gentoo import (
    file_tools,
    package_source_extraction,
    path_protection,
    portage_compat,
    repos_conf,
    session_journal,
    url_fetch,
    warmup,
)

VALID_CONFIG = COMPLETE_CONFIG_BODY
"""The configuration ``load_config`` accepts: complete, loopback, credential
— every section and key the strict loader requires (ADR 0033)."""


@pytest.fixture()
def startup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, dict[str, int]]:
    """A valid config path plus neutered collaborators and call counters.

    Everything ``main()`` would let touch the host — the journal, the
    protection rules, the read limits, the fetch and extraction bounds, the
    warm-up — or serve with (``build_server``, ``serve``) is replaced by a
    counting no-op, and the repos-base env bridge is registered with
    monkeypatch so the test leaves no environment behind. The counters
    report ``build``, ``serve``, and ``journal`` calls.
    """
    config_path = tmp_path / "mcp-gentoo.toml"
    config_path.write_text(VALID_CONFIG, encoding="utf-8")
    calls = {"build": 0, "serve": 0, "journal": 0}
    for module, name in (
        (session_journal, "configure"),
        (path_protection, "configure"),
        (file_tools, "configure_read_limits"),
        (url_fetch, "configure_fetch"),
        (package_source_extraction, "configure_extraction"),
        (warmup, "start_warmup"),
    ):
        monkeypatch.setattr(module, name, lambda *args, **kwargs: None)

    def _count_journal(*args: Any, **kwargs: Any) -> None:
        calls["journal"] += 1

    monkeypatch.setattr(session_journal, "configure", _count_journal)
    monkeypatch.setitem(os.environ, repos_conf.REPOS_BASE_ENV_VAR, "")

    def _build_server(config: Any) -> Any:
        calls["build"] += 1
        return object()

    async def _serve(server: Any, config: Any) -> None:
        calls["serve"] += 1

    monkeypatch.setattr(main_module, "build_server", _build_server)
    monkeypatch.setattr(main_module, "serve", _serve)
    return config_path, calls


def test_compatible_portage_proceeds_to_serve(
    startup: tuple[Path, dict[str, int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path, calls = startup
    build_fake_portage(monkeypatch)

    assert main_module.main(["--config", str(config_path)]) == 0
    assert calls == {"build": 1, "serve": 1, "journal": 1}


def test_incompatible_portage_refuses_startup(
    startup: tuple[Path, dict[str, int]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_path, calls = startup
    build_fake_portage(monkeypatch)
    # A drifted shape: the installed database class is no longer a callable
    # contract — the report must name it and the whole run must stop.
    sys.modules["portage.dbapi.vartree"].vardbapi = object()

    assert main_module.main(["--config", str(config_path)]) == 1

    assert calls == {"build": 0, "serve": 0, "journal": 0}
    err = capsys.readouterr().err
    assert "Portage compatibility check FAILED" in err
    assert "vardbapi" in err
    assert "Host Portage: 3.0.0-fake" in err


def test_config_failure_precedes_the_gate(
    startup: tuple[Path, dict[str, int]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    # Design decision 4: the configuration check stays first — a malformed
    # file is what the administrator hears about, not the compatibility
    # report (which would only fire after the config was read).
    _, calls = startup
    build_fake_portage(monkeypatch)
    broken = tmp_path / "broken.toml"
    broken.write_text("this is not = = tom l\n", encoding="utf-8")

    assert main_module.main(["--config", str(broken)]) == 1

    assert calls == {"build": 0, "serve": 0, "journal": 0}
    err = capsys.readouterr().err
    assert "startup failed" in err
    assert "Portage compatibility" not in err


def test_gate_sees_the_module_the_server_uses() -> None:
    # The wiring is real: __main__ calls the gate module's single entry
    # point, so doctor and the server cannot drift apart (task 2.2 shares it).
    assert hasattr(portage_compat, "run_gate")
    assert main_module.portage_compat is portage_compat


def test_config_short_alias() -> None:
    # add-token-keygen task 3.1: the server's --config gains the -C short
    # alias so both entry points accept the same flag (design decision 8);
    # the default and the parsed value are unchanged.
    from mcp_gentoo.config import PRODUCTION_CONFIG_PATH

    config_path = Path("/tmp/mcp-gentoo-alias.toml")
    short = main_module._parse_args(["-C", str(config_path)])
    long_form = main_module._parse_args(["--config", str(config_path)])
    assert short.config == long_form.config == config_path
    assert main_module._parse_args([]).config == PRODUCTION_CONFIG_PATH
