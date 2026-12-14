from datetime import UTC, datetime
from uuid import uuid4

import pytest

from sapphire_flow.cli.level_corrections import _parser, _record
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.ids import StationId

BASE = ["--tenant", "chwrr", "--station", "447", "--operator", "op"]
RECORD = [
    "--method",
    "constant",
    "--basis",
    "surveyed_datum",
    "--offset-m",
    "-0.2",
    "--valid-from",
    "2026-01-01T00:00:00+00:00",
    "--reason",
    "surveyed",
    "--requested-by",
    "free text",
]


class TestParser:
    def test_dry_run_is_the_default(self) -> None:
        assert _parser().parse_args([*BASE, "add", *RECORD]).apply is False

    def test_apply_is_explicit(self) -> None:
        assert _parser().parse_args([*BASE, "--apply", "add", *RECORD]).apply is True

    def test_change_names_the_record_it_ends(self) -> None:
        args = _parser().parse_args(
            [*BASE, "change", "--id", "6f1d6a3e-0000-4000-8000-000000000001", *RECORD]
        )
        assert args.command == "change" and args.id.version == 4

    def test_a_timestamp_without_an_offset_is_refused(self) -> None:
        naive = [*RECORD]
        naive[naive.index("--valid-from") + 1] = "2026-01-01T00:00:00"
        with pytest.raises(SystemExit):
            _parser().parse_args([*BASE, "add", *naive])

    def test_an_unknown_method_is_refused(self) -> None:
        bad = [*RECORD]
        bad[bad.index("--method") + 1] = "quadratic"
        with pytest.raises(SystemExit):
            _parser().parse_args([*BASE, "add", *bad])

    def test_requested_by_is_documented_as_not_verified(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with pytest.raises(SystemExit):
            _parser().parse_args([*BASE, "add", "--help"])
        assert "verified person" in " ".join(capsys.readouterr().out.split())


class TestTimeLinear:
    ARGS = [
        "--method",
        "linear_time",
        "--basis",
        "estimated_from_pairs",
        "--offset-m",
        "0.019",
        "--offset-end-m",
        "0.041",
        "--valid-from",
        "2026-01-01T00:00:00+00:00",
        "--valid-to",
        "2026-02-01T00:00:00+00:00",
        "--fit-start",
        "2025-01-01T00:00:00+00:00",
        "--fit-end",
        "2025-06-01T00:00:00+00:00",
        "--reason",
        "drift",
        "--requested-by",
        "free text",
    ]

    def record(self, args: list[str]) -> object:
        parsed = _parser().parse_args([*BASE, "add", *args])
        return _record(parsed, StationId(uuid4()), ensure_utc(datetime.now(UTC)))

    def test_the_end_offset_reaches_the_record(self) -> None:
        record = self.record(self.ARGS)
        assert record.offset_end_m == 0.041  # type: ignore[attr-defined]

    def test_an_open_ended_time_linear_record_is_refused(self) -> None:
        without_end = [*self.ARGS]
        at = without_end.index("--valid-to")
        del without_end[at : at + 2]
        with pytest.raises(ValueError, match="end date"):
            self.record(without_end)

    def test_the_end_offset_is_required_for_it(self) -> None:
        without = [*self.ARGS]
        at = without.index("--offset-end-m")
        del without[at : at + 2]
        with pytest.raises(ValueError, match="offset_end_m"):
            self.record(without)
