"""Plan 805 A9: SAP3 shadow issues on the scoreboard and the D7 merge."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

import polars as pl
import pytest

from sapphire_flow.services.scoreboard import sap3_shadow
from sapphire_flow.services.scoreboard.extract import (
    DEGRADED_COLUMN,
    GAP_COLUMNS,
    ICON_COLUMN,
)
from sapphire_flow.services.scoreboard.schema import parse_forecast_table
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import PipelineCheckType, PipelineHealthStatus
from sapphire_flow.types.pipeline import PipelineHealthRecord
from tests.unit.services.scoreboard.frames import at, shadow_table

if TYPE_CHECKING:
    from datetime import datetime

MODEL_ID = "cmal_global_subdaily_pt"


def _record(
    issue_h: float,
    gauges: dict[str, dict[str, object]],
    *,
    checked_h: float | None = None,
    subject: str = MODEL_ID,
    check_type: PipelineCheckType = PipelineCheckType.SHADOW_ISSUE,
) -> PipelineHealthRecord:
    checked = ensure_utc(at(checked_h if checked_h is not None else issue_h + 8))
    return PipelineHealthRecord(
        check_type=check_type,
        checked_at=checked,
        status=PipelineHealthStatus.WARNING,
        subject=subject,
        detail=gauges,
        cycle_time=ensure_utc(at(issue_h)),
        created_at=checked,
    )


def _ok(icon: int | None = 1) -> dict[str, object]:
    return {"reason": "ok", "detail": None, "icon_filled_days": icon}


def _ok_gaps(days: int, bins: int, imported: int, icon: int = 1) -> dict[str, object]:
    return {
        **_ok(icon),
        "discharge_missing_days": days,
        "discharge_missing_bins": bins,
        "discharge_imported_hours": imported,
    }


def _degraded(
    days: int = 0, bins: int = 0, *, flag: bool | None = True
) -> dict[str, object]:
    return {**_ok_gaps(days, bins, 0), "degraded_input": flag}


def _fail(reason: str, detail: str | None = None) -> dict[str, object]:
    return {"reason": reason, "detail": detail, "icon_filled_days": None}


def _sap3(
    station: str,
    issue_h: float,
    *,
    n: int = 4,
    step_h: float = 3.0,
    first_lead_h: float = 0.0,
) -> pl.DataFrame:
    """`sap3_forecasts_to_long` output: START-stamped (first valid == issue)."""
    issue = at(issue_h)
    return parse_forecast_table(
        pl.DataFrame(
            {
                "source": "sap3",
                "model": MODEL_ID,
                "station_code": station,
                "issue_time_utc": [issue] * n,
                "valid_time_utc": [
                    issue + timedelta(hours=first_lead_h + i * step_h) for i in range(n)
                ],
                "q25": 1.0,
                "q50": 2.0,
                "q75": 3.0,
            }
        )
    )


def _window(start_h: float = 0.0, end_h: float = 1000.0) -> dict[str, datetime]:
    return {"start": ensure_utc(at(start_h)), "end": ensure_utc(at(end_h))}


class TestSelectShadowIssues:
    def test_only_this_models_shadow_issue_records_in_the_window(self) -> None:
        records = [
            _record(6, {"A": _ok()}),
            _record(12, {"A": _ok()}, subject="other_model"),
            _record(18, {"A": _ok()}, check_type=PipelineCheckType.FORECAST_FRESHNESS),
            _record(0, {"A": _ok()}),  # before the window
            _record(24, {"A": _ok()}),  # end is exclusive
        ]
        got = sap3_shadow.select_shadow_issues(
            records, model_id=MODEL_ID, **_window(3, 24)
        )
        assert [r.cycle_time for r in got] == [at(6)]


class TestLatestPerIssue:
    def test_a_rerun_leaves_one_record_per_issue_the_latest(self) -> None:
        first = _record(6, {"A": _fail("inputs_unavailable")}, checked_h=14)
        rerun = _record(6, {"A": _ok(2)}, checked_h=20)
        other = _record(12, {"A": _ok()}, checked_h=20)
        # the store returns checked_at DESC
        latest = sap3_shadow.latest_per_issue([rerun, other, first])
        assert latest == [rerun, other]

    def test_equal_checked_at_keeps_the_store_order_newest_id_first(self) -> None:
        newer = _record(6, {"A": _ok(1)}, checked_h=14)
        older = _record(6, {"A": _ok(3)}, checked_h=14)
        assert sap3_shadow.latest_per_issue([newer, older]) == [newer]


class TestIconDays:
    def test_newest_ok_entry_gives_the_value(self) -> None:
        records = [
            _record(6, {"A": _fail("model_failure")}, checked_h=20),  # rerun failed
            _record(6, {"A": _ok(2), "B": _ok(3)}, checked_h=14),
        ]
        icons = sap3_shadow.icon_days(sap3_shadow.issue_entries(records))
        got = {r["station_code"]: r[ICON_COLUMN] for r in icons.iter_rows(named=True)}
        assert got == {"A": 2, "B": 3}

    def test_two_ok_entries_the_newer_rerun_wins(self) -> None:
        older = _record(6, {"A": _ok(2)}, checked_h=14)
        newer = _record(6, {"A": _ok(3)}, checked_h=20)
        selected = sap3_shadow.select_shadow_issues(
            [older, newer], model_id=MODEL_ID, **_window()
        )
        table, _ = sap3_shadow.sap3_shadow_forecasts(
            _sap3("A", 6),
            sap3_shadow.icon_days(sap3_shadow.issue_entries(selected)),
            model=MODEL_ID,
            shift=sap3_shadow.SAP3_VALID_TIME_SHIFT,
        )
        assert table[ICON_COLUMN].unique().to_list() == [3]

    def test_malformed_detail_is_refused(self) -> None:
        bad = _record(6, {"A": "ok"})  # type: ignore[dict-item]
        with pytest.raises(ValueError, match="SHADOW_ISSUE detail"):
            sap3_shadow.issue_entries([bad])


class TestSap3ShadowForecasts:
    def test_start_stamped_3h_rows_are_shifted_to_the_end_convention(self) -> None:
        icons = sap3_shadow.icon_days(
            sap3_shadow.issue_entries([_record(6, {"A": _ok(2)})])
        )
        table, unclassified = sap3_shadow.sap3_shadow_forecasts(
            _sap3("A", 6),
            icons,
            model=MODEL_ID,
            shift=sap3_shadow.SAP3_VALID_TIME_SHIFT,
        )
        assert timedelta(hours=3) == sap3_shadow.SAP3_VALID_TIME_SHIFT
        assert unclassified == 0
        assert table["valid_time_utc"].to_list() == [at(9), at(12), at(15), at(18)]
        assert table["lead_hours"].to_list() == [3.0, 6.0, 9.0, 12.0]
        assert table[ICON_COLUMN].to_list() == [2] * 4
        assert table["source"].unique().to_list() == ["shadow"]
        assert table["model"].unique().to_list() == [MODEL_ID]

    def test_without_the_shift_start_stamps_are_refused(self) -> None:
        icons = sap3_shadow.icon_days(
            sap3_shadow.issue_entries([_record(6, {"A": _ok(2)})])
        )
        with pytest.raises(ValueError, match="interval END"):
            sap3_shadow.sap3_shadow_forecasts(
                _sap3("A", 6), icons, model=MODEL_ID, shift=timedelta(0)
            )

    def test_end_stamped_rows_with_shift_zero_pass_unchanged(self) -> None:
        icons = sap3_shadow.icon_days(
            sap3_shadow.issue_entries([_record(6, {"A": _ok(1)})])
        )
        table, _ = sap3_shadow.sap3_shadow_forecasts(
            _sap3("A", 6, first_lead_h=3.0), icons, model=MODEL_ID, shift=timedelta(0)
        )
        assert table["valid_time_utc"].to_list()[0] == at(9)

    def test_a_daily_table_is_refused(self) -> None:
        icons = sap3_shadow.icon_days(
            sap3_shadow.issue_entries([_record(6, {"A": _ok(1)})])
        )
        with pytest.raises(ValueError, match="expected 3 h"):
            sap3_shadow.sap3_shadow_forecasts(
                _sap3("A", 6, step_h=24.0),
                icons,
                model=MODEL_ID,
                shift=sap3_shadow.SAP3_VALID_TIME_SHIFT,
            )

    def test_rows_without_an_icon_entry_are_excluded_and_counted(self) -> None:
        icons = sap3_shadow.icon_days(
            sap3_shadow.issue_entries([_record(6, {"A": _ok(1)})])
        )
        table, unclassified = sap3_shadow.sap3_shadow_forecasts(
            pl.concat([_sap3("A", 6), _sap3("B", 6), _sap3("A", 12)]),
            icons,
            model=MODEL_ID,
            shift=sap3_shadow.SAP3_VALID_TIME_SHIFT,
        )
        assert unclassified == 2
        assert table.select("station_code", "issue_time_utc").unique().rows() == [
            ("A", at(6))
        ]


class TestDischargeGaps:
    """Plan 805 A10b: issues with and without discharge gaps are reported apart."""

    def _table(self, gauges: dict[str, dict[str, object]]) -> pl.DataFrame:
        entries = sap3_shadow.issue_entries([_record(6, gauges)])
        table, _ = sap3_shadow.sap3_shadow_forecasts(
            pl.concat([_sap3(code, 6) for code in gauges]),
            sap3_shadow.icon_days(entries),
            gaps=sap3_shadow.gap_counts(entries),
            model=MODEL_ID,
            shift=sap3_shadow.SAP3_VALID_TIME_SHIFT,
        )
        return table

    def test_the_counts_of_the_newest_ok_entry_reach_the_forecast_rows(self) -> None:
        table = self._table({"A": _ok_gaps(1, 2, 30)})

        assert table.select(*GAP_COLUMNS).unique().rows() == [(1, 2, 30)]

    def test_a_record_without_the_counts_still_reads_as_unknown(self) -> None:
        table = self._table({"A": _ok(2)})  # written before A10b

        assert table[ICON_COLUMN].to_list() == [2] * 4
        assert table.select(*GAP_COLUMNS).unique().rows() == [(None, None, None)]

    def test_issues_split_into_with_without_and_unknown(self) -> None:
        table = self._table(
            {
                "A": _ok_gaps(0, 0, 0),
                "B": _ok_gaps(0, 0, 12),
                "C": _ok_gaps(0, 1, 0),
                "D": _ok_gaps(2, 0, 5),
                "E": _ok(1),
                "F": _degraded(1, 0),
            }
        )

        split = sap3_shadow.discharge_gap_split(table)

        assert split.rows() == [
            ("without_discharge_gaps", 2, 1),
            ("with_discharge_gaps", 2, 1),
            ("gaps_unknown", 1, 0),
            ("degraded_input", 1, 0),
        ]

    def test_every_group_is_listed_when_empty(self) -> None:
        split = sap3_shadow.discharge_gap_split(self._table({"A": _ok_gaps(0, 0, 0)}))

        assert split["gauge_issues"].to_list() == [1, 0, 0, 0]

    def test_a_degraded_issue_is_its_own_group_whatever_its_older_gaps(self) -> None:
        table = self._table({"A": _degraded(0, 0), "B": _degraded(2, 1)})

        split = sap3_shadow.discharge_gap_split(table)

        assert dict(split.select("group", "gauge_issues").rows()) == {
            "without_discharge_gaps": 0,
            "with_discharge_gaps": 0,
            "gaps_unknown": 0,
            "degraded_input": 2,
        }

    def test_a_record_without_the_degraded_key_reads_as_not_degraded(self) -> None:
        table = self._table({"A": _ok_gaps(0, 0, 0)})  # written before A10f

        assert table[DEGRADED_COLUMN].to_list() == [None] * 4
        assert sap3_shadow.discharge_gap_split(table)["gauge_issues"].to_list() == [
            1,
            0,
            0,
            0,
        ]
        assert sap3_shadow.without_degraded(table).height == table.height

    def test_a_false_label_is_kept_and_a_true_label_is_dropped(self) -> None:
        table = self._table({"A": _degraded(flag=False), "B": _degraded()})

        kept = sap3_shadow.without_degraded(table)

        assert kept["station_code"].unique().to_list() == ["A"]
        assert table[DEGRADED_COLUMN].unique().sort().to_list() == [False, True]

    def test_without_degraded_leaves_a_table_without_the_column_alone(self) -> None:
        bare = pl.DataFrame({"station_code": ["A"]})

        assert sap3_shadow.without_degraded(bare).equals(bare)

    def test_merging_with_track_b_leaves_its_counts_null(self) -> None:
        records = [_record(12, {"A": _ok_gaps(1, 0, 4)})]
        entries = sap3_shadow.issue_entries(records)
        sap3_long = _sap3("A", 12)
        sap3_table, _ = sap3_shadow.sap3_shadow_forecasts(
            sap3_long,
            sap3_shadow.icon_days(entries),
            gaps=sap3_shadow.gap_counts(entries),
            model=MODEL_ID,
            shift=sap3_shadow.SAP3_VALID_TIME_SHIFT,
        )

        forecasts, _ = sap3_shadow.merge_tracks(
            track_b=shadow_table(issue_h=6, n=4, station="A"),
            track_b_failures=pl.DataFrame(schema=sap3_shadow.FAILURE_COLUMNS),
            sap3=sap3_table,
            sap3_failures=sap3_shadow.sap3_failures(
                sap3_shadow.latest_per_issue(records), sap3_long
            ),
            switch_at=ensure_utc(at(12)),
            model=MODEL_ID,
        )

        got = dict(
            forecasts.group_by("issue_time_utc")
            .agg(pl.col("discharge_missing_days").first())
            .rows()
        )
        assert got == {at(6): None, at(12): 1}


class TestIssuesWithoutRecord:
    def test_every_6h_issue_in_the_window_without_a_record(self) -> None:
        records = [_record(6, {"A": _ok()}), _record(18, {"A": _ok()})]
        # start 01:00 rounds up to 06Z; end 24 is exclusive
        got = sap3_shadow.issues_without_record(
            records, start=ensure_utc(at(1)), end=ensure_utc(at(24))
        )
        assert got == [at(12)]

    def test_start_on_a_boundary_is_included(self) -> None:
        got = sap3_shadow.issues_without_record(
            [], start=ensure_utc(at(6)), end=ensure_utc(at(12))
        )
        assert got == [at(6)]


class TestSap3Failures:
    def test_expected_minus_stored_with_the_category_as_reason(self) -> None:
        record = _record(
            6,
            {
                "A": _ok(1),
                "B": _fail("inputs_unavailable", "past_discharge"),
                "C": _fail("model_failure"),
                "D": _ok(1),  # says ok, but no current forecast was found
            },
        )
        got = sap3_shadow.sap3_failures([record], _sap3("A", 6)).sort("station_code")
        assert got.select("station_code", "reason", "detail").rows() == [
            ("B", "past_discharge", "inputs_unavailable"),
            ("C", "model_failure", "model_failure"),
            ("D", "not_stored", "ok"),
        ]
        assert got["run_at_utc"].to_list() == [at(14)] * 3

    def test_a_gauge_with_a_stored_forecast_is_never_a_failure(self) -> None:
        """A rerun that failed for a gauge the first run stored: the stored
        forecast is current, so the gauge-issue is a forecast, not a failure."""
        rerun = _record(6, {"A": _fail("model_failure")}, checked_h=20)
        latest = sap3_shadow.latest_per_issue([rerun])
        assert sap3_shadow.sap3_failures(latest, _sap3("A", 6)).is_empty()

    def test_rerun_duplicates_collapse(self) -> None:
        first = _record(6, {"B": _fail("model_failure")}, checked_h=14)
        rerun = _record(6, {"B": _fail("inputs_unavailable", "statics")}, checked_h=20)
        latest = sap3_shadow.latest_per_issue([rerun, first])
        got = sap3_shadow.sap3_failures(latest, _sap3("A", 6))
        assert got.select("station_code", "reason").rows() == [("B", "statics")]


class TestMergeTracks:
    SWITCH = ensure_utc(at(12))

    def _merge(self) -> tuple[pl.DataFrame, pl.DataFrame]:
        # Track B and SAP3 both issued 6Z and 12Z (the overlap window)
        track_b = pl.concat(
            [
                shadow_table(issue_h=6, n=4, station=s, model="cmal_global_subdaily_PT")
                for s in ("A", "B")
            ]
            + [shadow_table(issue_h=12, n=4, station="A")]
        )
        track_b_failures = pl.DataFrame(
            {
                "issue_time_utc": [at(6), at(12)],
                "station_code": ["C", "B"],
                "reason": ["past_weather", "past_discharge"],
                "detail": [None, None],
                "run_at_utc": [at(13), at(19)],
            }
        )
        records = [
            _record(6, {"A": _ok(1), "B": _ok(1), "C": _ok(1)}),
            _record(12, {"A": _ok(2), "B": _ok(2), "C": _fail("model_failure")}),
        ]
        sap3_long = pl.concat(
            [_sap3(s, h) for h in (6, 12) for s in ("A", "B")] + [_sap3("C", 6)]
        )
        icons = sap3_shadow.icon_days(sap3_shadow.issue_entries(records))
        sap3_table, _ = sap3_shadow.sap3_shadow_forecasts(
            sap3_long, icons, model=MODEL_ID, shift=sap3_shadow.SAP3_VALID_TIME_SHIFT
        )
        return sap3_shadow.merge_tracks(
            track_b=track_b,
            track_b_failures=track_b_failures,
            sap3=sap3_table,
            sap3_failures=sap3_shadow.sap3_failures(
                sap3_shadow.latest_per_issue(records), sap3_long
            ),
            switch_at=self.SWITCH,
            model=MODEL_ID,
        )

    def test_no_gauge_issue_is_counted_twice(self) -> None:
        forecasts, failures = self._merge()
        keys = forecasts.select("station_code", "issue_time_utc").unique()
        both = pl.concat([keys, failures.select("station_code", "issue_time_utc")])
        assert both.height == both.unique().height
        assert forecasts.height == keys.height * 4

    def test_track_b_before_the_switch_sap3_from_it(self) -> None:
        forecasts, failures = self._merge()
        got = sorted(
            forecasts.group_by("station_code", "issue_time_utc")
            .agg(pl.col(ICON_COLUMN).first())
            .rows()
        )
        # 6Z from Track B (icon 1, its C failure); 12Z from SAP3 (icon 2), not
        # Track B's 12Z rows or its 12Z failure of B
        assert got == [
            ("A", at(6), 1),
            ("A", at(12), 2),
            ("B", at(6), 1),
            ("B", at(12), 2),
        ]
        assert sorted(failures.select("station_code", "issue_time_utc").rows()) == [
            ("C", at(6)),
            ("C", at(12)),
        ]
        assert forecasts["model"].unique().to_list() == [MODEL_ID]
        assert forecasts["source"].unique().to_list() == ["shadow"]

    def test_a_gauge_issue_both_forecast_and_failed_is_refused(self) -> None:
        bad_failures = pl.DataFrame(
            {
                "issue_time_utc": [at(6)],
                "station_code": ["A"],
                "reason": ["past_weather"],
                "detail": [None],
                "run_at_utc": [at(13)],
            }
        )
        with pytest.raises(ValueError, match="counted twice"):
            sap3_shadow.merge_tracks(
                track_b=shadow_table(issue_h=6, n=4, station="A"),
                track_b_failures=bad_failures,
                sap3=shadow_table(issue_h=12, n=4, station="A").head(0),
                sap3_failures=bad_failures.head(0),
                switch_at=self.SWITCH,
                model=MODEL_ID,
            )
