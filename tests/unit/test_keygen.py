"""Unit tests for the ``mcp-gentoo-keygen`` utility (add-token-keygen).

The contract under test is the ``credential-generation`` capability: the
refusals (missing, malformed, keyless configuration), the in-place write
that changes only the token line, the confirmation matrix (TTY accept and
decline, placeholder, ``-f``, non-TTY), the outcome reporting, and the
non-disclosure of the credential value. No test touches the real
production configuration path or a real terminal: stdin is the injected
:class:`FakeStdin`, and the report stream is captured through ``capsys``
the way ``test_main.py`` captures the server's.
"""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
from conftest import COMPLETE_CONFIG_BODY

import mcp_gentoo_keygen.__main__ as keygen
from mcp_gentoo.config import DEV_PLACEHOLDER_TOKEN, load_config

REAL_TOKEN = "a-real-credential-nobody-should-see"

CONFIG_BODY = (
    "# mcp-gentoo configuration — test fixture.\n"
    + COMPLETE_CONFIG_BODY.replace('token = "unit-test-token"', 'token = "{token}"', 1)
    + "\n# A comment that must survive the edit.\n"
)
"""A complete configuration (the strict loader requires every section —
ADR 0033) with a ``{token}`` placeholder and a comment the edit must
leave untouched."""


class FakeStdin:
    """A stdin stand-in: an isatty answer, canned replies, and a call counter.

    ``read_calls`` is what the no-prompt scenarios assert on: a reply list
    that stays empty would decline any prompt actually shown, so a success
    with ``read_calls == 0`` proves no confirmation was ever requested.
    """

    def __init__(self, *, tty: bool, replies: list[str] | None = None) -> None:
        self._tty = tty
        self._replies = list(replies or [])
        self.read_calls = 0

    def isatty(self) -> bool:
        return self._tty

    def readline(self) -> str:
        self.read_calls += 1
        return self._replies.pop(0) if self._replies else ""


def write_config(tmp_path: Path, token: str, name: str = "config.toml") -> Path:
    """Write the fixture configuration with *token* and return its path."""
    path = tmp_path / name
    path.write_text(CONFIG_BODY.format(token=token), encoding="utf-8")
    return path


def run_main(monkeypatch: pytest.MonkeyPatch, stdin: FakeStdin, *args: str) -> int:
    """Invoke the utility's ``main`` with *stdin* injected."""
    monkeypatch.setattr(sys, "stdin", stdin)
    return keygen.main(list(args))


def saved_token(path: Path) -> str:
    """The ``server.token`` value a written configuration carries."""
    data: dict[str, Any] = tomllib.loads(path.read_text(encoding="utf-8"))
    server = data["server"]
    assert isinstance(server, dict)
    token = server["token"]
    assert isinstance(token, str)
    return token


# --- task 2.2: refusals and the in-place write --------------------------------------


def test_missing_config_is_refused_naming_the_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "absent.toml"

    code = run_main(monkeypatch, FakeStdin(tty=False), "-C", str(target))

    assert code == 1
    err = capsys.readouterr().err
    assert "configuration missing" in err
    assert str(target) in err
    assert not target.exists()


def test_invalid_toml_is_refused_and_the_file_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "broken.toml"
    target.write_text("this is not = = tom l\n", encoding="utf-8")
    before = target.read_bytes()

    code = run_main(monkeypatch, FakeStdin(tty=False), "-C", str(target))

    assert code == 1
    err = capsys.readouterr().err
    assert "not valid TOML" in err
    assert str(target) in err
    assert target.read_bytes() == before


def test_missing_token_key_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "keyless.toml"
    target.write_text('[server]\nhost = "127.0.0.1"\nport = 1337\n', encoding="utf-8")
    before = target.read_bytes()

    code = run_main(monkeypatch, FakeStdin(tty=False), "-C", str(target))

    assert code == 1
    assert "no token key" in capsys.readouterr().err
    assert target.read_bytes() == before


def test_non_string_token_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "numeric.toml"
    target.write_text('[server]\nhost = "127.0.0.1"\nport = 1337\ntoken = 5\n', encoding="utf-8")
    before = target.read_bytes()

    code = run_main(monkeypatch, FakeStdin(tty=False), "-C", str(target))

    assert code == 1
    assert "must be a string" in capsys.readouterr().err
    assert target.read_bytes() == before


def test_unlocatable_token_value_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A multi-line string parses, but the line matcher cannot replace it:
    # the run refuses rather than guesses (design decision 4).
    target = tmp_path / "multiline.toml"
    target.write_text(
        '[server]\nhost = "127.0.0.1"\nport = 1337\ntoken = """multi\nline"""\n',
        encoding="utf-8",
    )
    before = target.read_bytes()

    code = run_main(monkeypatch, FakeStdin(tty=False), "-C", str(target))

    assert code == 1
    assert "cannot locate the token assignment" in capsys.readouterr().err
    assert target.read_bytes() == before


def test_success_replaces_only_the_token_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = write_config(tmp_path, DEV_PLACEHOLDER_TOKEN)
    before = target.read_text(encoding="utf-8")

    code = run_main(monkeypatch, FakeStdin(tty=False), "-C", str(target))

    assert code == 0
    after = target.read_text(encoding="utf-8")
    new_token = saved_token(target)
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", new_token)
    assert new_token != DEV_PLACEHOLDER_TOKEN
    expected = before.replace(f'token = "{DEV_PLACEHOLDER_TOKEN}"', f'token = "{new_token}"')
    assert after == expected
    # No temp-file leftovers: the atomic write replaced into place.
    assert [p.name for p in tmp_path.iterdir()] == ["config.toml"]
    # The result loads as valid server configuration carrying the new value.
    assert load_config(target).token == new_token


def test_the_named_target_is_the_only_file_touched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chosen = write_config(tmp_path, DEV_PLACEHOLDER_TOKEN, name="chosen.toml")
    other = write_config(tmp_path, DEV_PLACEHOLDER_TOKEN, name="other.toml")
    other_before = other.read_bytes()

    code = run_main(monkeypatch, FakeStdin(tty=False), "-C", str(chosen))

    assert code == 0
    assert saved_token(chosen) != DEV_PLACEHOLDER_TOKEN
    assert other.read_bytes() == other_before


# --- task 2.3: the confirmation matrix ------------------------------------------------


def test_tty_accept_replaces_the_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = write_config(tmp_path, REAL_TOKEN)
    stdin = FakeStdin(tty=True, replies=["y\n"])

    code = run_main(monkeypatch, stdin, "-C", str(target))

    assert code == 0
    assert stdin.read_calls == 1
    assert saved_token(target) != REAL_TOKEN


def test_tty_decline_leaves_the_file_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    target = write_config(tmp_path, REAL_TOKEN)
    before = target.read_bytes()
    stdin = FakeStdin(tty=True, replies=["n\n"])

    code = run_main(monkeypatch, stdin, "-C", str(target))

    assert code == 1
    assert target.read_bytes() == before
    assert "credential not changed" in capsys.readouterr().err


def test_tty_eof_declines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # An EOF at the prompt (Ctrl+D): no answer, no replacement.
    target = write_config(tmp_path, REAL_TOKEN)
    before = target.read_bytes()
    stdin = FakeStdin(tty=True)

    code = run_main(monkeypatch, stdin, "-C", str(target))

    assert code == 1
    assert target.read_bytes() == before


def test_placeholder_is_replaced_without_asking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = write_config(tmp_path, DEV_PLACEHOLDER_TOKEN)
    stdin = FakeStdin(tty=True)  # empty replies: any prompt shown would decline

    code = run_main(monkeypatch, stdin, "-C", str(target))

    assert code == 0
    assert stdin.read_calls == 0  # no prompt was ever shown
    assert saved_token(target) != DEV_PLACEHOLDER_TOKEN


def test_force_replaces_without_asking(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = write_config(tmp_path, REAL_TOKEN)
    stdin = FakeStdin(tty=True)

    code = run_main(monkeypatch, stdin, "-f", "-C", str(target))

    assert code == 0
    assert stdin.read_calls == 0
    assert saved_token(target) != REAL_TOKEN


def test_non_tty_proceeds_without_asking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    target = write_config(tmp_path, REAL_TOKEN)
    stdin = FakeStdin(tty=False)

    code = run_main(monkeypatch, stdin, "-C", str(target))

    assert code == 0
    assert stdin.read_calls == 0
    # Decision (A): the run still reports its outcome.
    assert "credential written" in capsys.readouterr().err


# --- task 2.4: reporting and non-disclosure -------------------------------------------


def test_success_report_names_the_file_and_never_the_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    target = write_config(tmp_path, DEV_PLACEHOLDER_TOKEN)

    code = run_main(monkeypatch, FakeStdin(tty=False), "-C", str(target))

    assert code == 0
    captured = capsys.readouterr()
    new_token = saved_token(target)
    assert str(target) in captured.err
    assert captured.out == ""
    assert new_token not in captured.out
    assert new_token not in captured.err


def test_failure_report_never_the_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    target = write_config(tmp_path, REAL_TOKEN)
    stdin = FakeStdin(tty=True, replies=["n\n"])

    code = run_main(monkeypatch, stdin, "-C", str(target))

    captured = capsys.readouterr()
    assert code == 1
    assert "credential not changed" in captured.err
    assert REAL_TOKEN not in captured.out
    assert REAL_TOKEN not in captured.err


def test_the_prompt_goes_to_stderr_not_stdout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    target = write_config(tmp_path, REAL_TOKEN)
    stdin = FakeStdin(tty=True, replies=["y\n"])

    code = run_main(monkeypatch, stdin, "-C", str(target))

    captured = capsys.readouterr()
    assert code == 0
    assert captured.out == ""
    assert "Replace it?" in captured.err
