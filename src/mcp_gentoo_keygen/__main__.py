"""Command-line entry point for ``mcp-gentoo-keygen``.

Generates a cryptographically secure bearer credential and saves it into the
``server.token`` key of the target configuration file — the utility behind
the rotation procedure in ``docs/deployment.md``. The target is selected
with ``-C, --config`` (default: the production path); ``-f, --force``
replaces an existing credential without asking.

The behavior contract (the ``credential-generation`` capability):

- A missing configuration file is refused, naming the expected path; the
  utility never creates one — the project ships artifacts, it does not
  deploy.
- An unusable file — not valid TOML, no ``server.token`` key, or a token
  value beyond the line matcher's reach — is refused with its reason; the
  file is left untouched.
- Replacing a credential that is not the development placeholder requires
  confirmation: an interactive prompt when stdin is a TTY and ``-f`` was not
  given; a declined confirmation leaves the file unchanged. The placeholder
  and ``-f`` replace without asking, and a non-TTY stdin proceeds without
  asking — a scripted run must never hang on an answer that can never come.
- The credential value is never printed or logged. Reports — success naming
  the file written, every failure naming its reason — go through the
  project's stderr logging (ADR 0002, ADR 0018); the exit code is 0 only
  when a credential was saved.

The write itself is an in-place line edit (design decision 4): the file is
comment-heavy and the admin's formatting is not ours to reformat, so only
the ``token`` assignment line changes — atomically (temp file plus
``os.replace``), then re-parsed to verify the saved value before the run
reports success.
"""

from __future__ import annotations

import argparse
import contextlib
import logging
import os
import re
import secrets
import shutil
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import Any, TextIO

from mcp_gentoo.config import DEV_PLACEHOLDER_TOKEN, PRODUCTION_CONFIG_PATH
from mcp_gentoo.logging_setup import setup_logging

logger = logging.getLogger("mcp_gentoo_keygen")

_CREDENTIAL_BYTES = 32
"""The generated credential's entropy: 256 bits from the stdlib CSPRNG."""

_SECTION_HEADER_RE = re.compile(r"^\s*\[(?!\[)([^\]]+)\]\s*(?:#.*)?$")
"""One TOML table header line, capturing the table name.

The ``(?!\\[)`` lookahead keeps array-of-tables headers (``[[x]]``) from
matching with a wrong capture: the ``server`` table is always a plain
table.
"""

_TOKEN_LINE_RE = re.compile(r"""^(\s*token\s*=\s*)(["'])(.*?)\2(\s*(?:#.*)?)$""")
"""One ``token = "<string>"`` assignment line, in four groups.

Group 1 is the prefix (indentation, spacing around the ``=``), group 2 the
quote character, group 3 the value, group 4 the suffix (trailing whitespace
and an optional comment). A replacement keeps the prefix and the suffix and
canonicalizes the value to a double-quoted basic string — the generated
credential's alphabet needs no escaping in either quote style.
"""


class KeygenRefusal(Exception):
    """The operation cannot proceed; the message is the operator-facing reason.

    Every refusal names what went wrong and where. No refusal carries a
    credential value.
    """


def generate_credential() -> str:
    """A fresh bearer credential: 256 bits from the stdlib CSPRNG.

    The URL-safe alphabet (``A-Za-z0-9-_``) needs no TOML escaping, and the
    value satisfies the server's credential validation: non-empty, no
    leading or trailing whitespace (design decision 5).
    """
    return secrets.token_urlsafe(_CREDENTIAL_BYTES)


def read_target(path: Path) -> str:
    """Read the target configuration file's text.

    Raises:
        KeygenRefusal: If the file is missing — the message names the path
            and the template, and nothing is created — or cannot be read or
            decoded as UTF-8.
    """
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        raise KeygenRefusal(
            f"configuration missing: {path} — create the file first "
            "(deployment/config.example.toml is the documented template); "
            "the utility never creates configuration files"
        ) from None
    except OSError as exc:
        raise KeygenRefusal(f"cannot read configuration file {path}: {exc}") from exc
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise KeygenRefusal(f"configuration file {path} is not valid UTF-8: {exc}") from exc


def current_token(text: str, path: Path) -> str:
    """The configured ``server.token`` value.

    Raises:
        KeygenRefusal: If *text* is not valid TOML (naming the file and the
            parse problem), the ``[server]`` section carries no ``token``
            key, or the value is not a string.
    """
    try:
        data: Any = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise KeygenRefusal(f"configuration file {path} is not valid TOML: {exc}") from exc
    section = data.get("server")
    if not isinstance(section, dict) or "token" not in section:
        raise KeygenRefusal(f"configuration file {path}: the [server] section carries no token key")
    token = section["token"]
    if not isinstance(token, str):
        raise KeygenRefusal(f"configuration file {path}: server.token must be a string")
    return token


def locate_token_line(text: str) -> int | None:
    """The index of the ``token`` assignment line inside ``[server]``.

    Scans the section structure: header lines switch the current section,
    and only lines inside ``[server]`` matching the token-assignment grammar
    count. ``None`` when there is no such line — a value tomllib accepts (a
    multi-line string, for one) can still be beyond the line matcher's
    reach, and the caller refuses rather than guessing.
    """
    in_server = False
    for index, line in enumerate(text.splitlines()):
        header = _SECTION_HEADER_RE.match(line)
        if header is not None:
            in_server = header.group(1) == "server"
            continue
        if in_server and _TOKEN_LINE_RE.match(line) is not None:
            return index
    return None


def replace_token_line(text: str, index: int, new_token: str) -> str:
    """The file text with the ``token`` line at *index* carrying *new_token*.

    Only that line changes: its prefix (indentation and spacing) and suffix
    (trailing comment) are preserved, and the value becomes a double-quoted
    basic string.
    """
    lines = text.splitlines(keepends=True)
    line = lines[index]
    ending = "\n" if line.endswith("\n") else ""
    core = line[: -len(ending)] if ending else line
    match = _TOKEN_LINE_RE.match(core)
    if match is None:
        raise KeygenRefusal(f"internal error: line {index + 1} is no longer a token assignment")
    lines[index] = f'{match.group(1)}"{new_token}"{match.group(4)}{ending}'
    return "".join(lines)


def write_atomically(path: Path, content: str) -> None:
    """Replace *path*'s content atomically.

    A temp file in the same directory takes the content, receives the
    original's mode via ``shutil.copystat`` (best-effort: a failure leaves
    the temp file at ``mkstemp``'s own ``0600`` — the secure default for a
    credential-bearing configuration), and ``os.replace`` moves it into
    place. A crash mid-write leaves the old file intact, never a truncated
    configuration.

    Raises:
        KeygenRefusal: If the temp file cannot be written or replaced; the
            temp file is removed on that path.
    """
    descriptor, temp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
    )
    temp = Path(temp_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
        shutil.copystat(path, temp)
        os.replace(temp, path)
    except OSError as exc:
        with contextlib.suppress(OSError):
            temp.unlink(missing_ok=True)
        raise KeygenRefusal(f"cannot write configuration file {path}: {exc}") from exc


def verify_written(path: Path, expected_token: str) -> None:
    """Re-read *path* and confirm its ``server.token`` is *expected_token*.

    The write is verified, not assumed: a file that no longer parses, or
    whose token is not the generated value, fails the run. The refusal never
    carries the credential value.

    Raises:
        KeygenRefusal: If verification fails.
    """
    try:
        data: Any = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise KeygenRefusal(f"the written configuration {path} failed verification: {exc}") from exc
    section = data.get("server")
    if not isinstance(section, dict) or section.get("token") != expected_token:
        raise KeygenRefusal(
            f"the written configuration {path} failed verification: "
            "server.token is not the generated credential"
        )


def confirm_replacement(current: str, *, force: bool, stdin: TextIO) -> bool:
    """Whether the existing credential may be replaced (design decision 6).

    - ``force``, or the current value is the development placeholder: yes,
      without asking.
    - stdin is not a TTY: yes — a scripted run has no one to ask, and
      hanging on an answer that can never come would be worse than
      proceeding; the outcome report still follows.
    - otherwise: a prompt on stderr, and only an explicit affirmative
      answer (``y``/``yes``) replaces. EOF and interrupts decline.
    """
    if force or current == DEV_PLACEHOLDER_TOKEN:
        return True
    if not stdin.isatty():
        return True
    sys.stderr.write("The configuration carries a real credential. Replace it? [y/N] ")
    sys.stderr.flush()
    try:
        answer = stdin.readline().strip().lower()
    except KeyboardInterrupt:
        return False
    return answer in ("y", "yes")


def run(config_path: Path, *, force: bool, stdin: TextIO) -> int:
    """The whole operation; returns the process exit code.

    Exit 0 only when a credential was saved. Every refusal and the declined
    confirmation report their reason and return non-zero; no code path
    reports a credential value.
    """
    text = read_target(config_path)
    current = current_token(text, config_path)
    index = locate_token_line(text)
    if index is None:
        raise KeygenRefusal(
            f"cannot locate the token assignment in the [server] section of {config_path}; "
            "the file is unusable as-is"
        )
    if not confirm_replacement(current, force=force, stdin=stdin):
        logger.warning("credential not changed: the replacement was declined")
        return 1
    token = generate_credential()
    write_atomically(config_path, replace_token_line(text, index, token))
    verify_written(config_path, token)
    logger.info("credential written to %s — restart the service for it to take effect", config_path)
    return 0


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="mcp-gentoo-keygen",
        description=(
            "Generate a bearer credential and save it into the mcp-gentoo "
            "configuration file's server.token key."
        ),
    )
    parser.add_argument(
        "-C",
        "--config",
        type=Path,
        default=PRODUCTION_CONFIG_PATH,
        metavar="PATH",
        help=(
            "configuration file to update (default: %(default)s); "
            "the file must exist — the utility never creates it"
        ),
    )
    parser.add_argument(
        "-f",
        "--force",
        action="store_true",
        help="replace an existing credential without asking",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Run the utility. Returns the process exit code.

    Args:
        argv: Command-line arguments; ``None`` means ``sys.argv``.

    Returns:
        ``0`` when a credential was saved, ``1`` on a refusal or a declined
        confirmation, or argparse's own non-zero code for bad arguments.
    """
    args = _parse_args(argv)
    # A one-shot tool's outcome report must never be filtered by the
    # service's [logging] level: success and failure are the utility's
    # whole output, so the level is fixed here (design decision 7), and
    # logging_setup stays the only logging-configuring module (ADR 0018).
    setup_logging("info")
    try:
        return run(args.config, force=args.force, stdin=sys.stdin)
    except KeygenRefusal as exc:
        logger.error("%s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
