"""Unit tests for the shared timestamp helper (:mod:`mcp_gentoo.timestamps`).

Hermetic: every assertion goes through the ``tz`` seam or pins the process
timezone, so the suite renders deterministically on any host (design decision
2). The format under test — host-local ISO-8601 with a UTC offset at second
precision — is what the rest of the server reports.
"""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from mcp_gentoo import timestamps

# 2023-11-14T22:13:20Z — the fixed instant every offset below is read against.
_EPOCH = 1_700_000_000


def test_none_renders_none() -> None:
    assert timestamps.format_local(None) is None
    assert timestamps.format_local(None, ZoneInfo("Europe/Moscow")) is None


def test_fixed_zone_renders_with_its_offset() -> None:
    moscow = ZoneInfo("Europe/Moscow")
    assert timestamps.format_local(_EPOCH, moscow) == "2023-11-15T01:13:20+03:00"
    assert timestamps.format_local(_EPOCH, UTC) == "2023-11-14T22:13:20+00:00"


def test_output_carries_an_offset_and_never_a_z_suffix() -> None:
    for zone in (ZoneInfo("Europe/Moscow"), UTC, ZoneInfo("Asia/Tokyo")):
        rendered = timestamps.format_local(_EPOCH, zone)
        assert rendered is not None
        assert not rendered.endswith("Z")
        # An offset-bearing string parses back to an aware datetime.
        assert datetime.fromisoformat(rendered).tzinfo is not None


def test_default_path_renders_host_local() -> None:
    # The production path reads the host clock through astimezone(); pinning TZ
    # keeps it deterministic. Asia/Tokyo is +09:00 year-round (no DST).
    original = os.environ.get("TZ")
    os.environ["TZ"] = "Asia/Tokyo"
    time.tzset()
    try:
        assert timestamps.format_local(_EPOCH) == "2023-11-15T07:13:20+09:00"
    finally:
        if original is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = original
        time.tzset()
