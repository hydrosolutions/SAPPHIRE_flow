from __future__ import annotations

import importlib.util
from datetime import UTC, datetime
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[2] / "scripts" / "backfill_bafu_hourly.py"
_spec = importlib.util.spec_from_file_location("backfill_bafu_hourly", _PATH)
assert _spec and _spec.loader
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)


class TestParseCutoff:
    def test_naive_and_utc_accepted(self) -> None:
        want = datetime(2026, 7, 1, tzinfo=UTC)
        assert _mod.parse_cutoff("2026-07-01") == want
        assert _mod.parse_cutoff("2026-07-01T00:00:00+00:00") == want

    def test_non_utc_offset_rejected(self) -> None:
        with pytest.raises(ValueError, match="UTC"):
            _mod.parse_cutoff("2026-07-01T00:00:00+02:00")
