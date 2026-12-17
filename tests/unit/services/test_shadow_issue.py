"""Plan 805 A5b — the shadow issue stamp and the SHADOW_ISSUE record."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from uuid import uuid4

import pytest

from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.services.operational_inputs import (
    DegradedInput,
    OperationalInputMetadata,
)
from sapphire_flow.services.shadow_issue import (
    DischargeGaps,
    ShadowGaugeOutcome,
    ShadowIssueLedger,
    group_member_outcomes,
    shadow_issue_detail,
    shadow_issue_time,
)
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import (
    NwpCycleSource,
    ObservationQcCoverage,
    PipelineHealthStatus,
    WarmUpSource,
)
from sapphire_flow.types.group_input import (
    GroupMemberInputIssue,
    GroupMemberInputReason,
)
from sapphire_flow.types.ids import ModelId, StationId

_A = StationId(uuid4())
_B = StationId(uuid4())
_CODES = {_A: "2056", _B: "2099"}


def _utc(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=UTC)


class TestShadowIssueTime:
    @pytest.mark.parametrize(
        ("start", "issue"),
        [
            (_utc(17, 1, 30), _utc(16, 18)),
            (_utc(17, 7, 30), _utc(17, 0)),
            (_utc(17, 13, 30), _utc(17, 6)),
            (_utc(17, 19, 30), _utc(17, 12)),
            (_utc(17, 6), _utc(17, 0)),
            # mid-window: a 3 h grid would give 21:00 here
            (_utc(17, 4, 30), _utc(16, 18)),
            (datetime(2026, 12, 17, 5, 59, 59, tzinfo=UTC), _utc(16, 18)),
        ],
    )
    def test_cron_run_is_the_floored_slot_minus_6h(
        self, start: datetime, issue: datetime
    ) -> None:
        assert shadow_issue_time(None, start) == issue

    def test_a_non_utc_scheduled_start_is_converted(self) -> None:
        cet = timezone(timedelta(hours=1))
        start = datetime(2026, 12, 17, 8, 30, tzinfo=cet)  # 07:30 UTC

        assert shadow_issue_time(None, start) == _utc(17, 0)

    def test_a_string_scheduled_start_is_parsed(self) -> None:
        assert shadow_issue_time(None, "2026-12-17T07:30:00+00:00") == _utc(17, 0)

    def test_explicit_cycle_time_on_the_grid_is_the_issue(self) -> None:
        assert shadow_issue_time("2026-12-17T12:00:00", _utc(17, 19, 30)) == (
            _utc(17, 12)
        )

    @pytest.mark.parametrize(
        "cycle_time",
        ["2026-12-17T07:00:00", "2026-12-17T06:30:00", "2026-12-17T03:00:00"],
    )
    def test_explicit_cycle_time_off_the_grid_is_refused(self, cycle_time: str) -> None:
        with pytest.raises(ConfigurationError, match="6 h boundary"):
            shadow_issue_time(cycle_time, None)

    @pytest.mark.parametrize("start", [None, datetime(2026, 12, 17, 7, 30)])
    def test_without_a_tz_aware_scheduled_start_it_refuses(self, start: object) -> None:
        with pytest.raises(ConfigurationError, match="scheduled start"):
            shadow_issue_time(None, start)


class TestGroupMemberOutcomes:
    def test_stored_member_is_ok_with_its_filled_days(self) -> None:
        out = group_member_outcomes(
            [_A], results={_A}, stored={_A}, filled_days={_A: 3}
        )

        assert out == {_A: ShadowGaugeOutcome(reason="ok", icon_filled_days=3)}

    def test_stored_member_carries_its_discharge_counts(self) -> None:
        out = group_member_outcomes(
            [_A, _B],
            results={_A},
            stored={_A},
            discharge_gaps={
                _A: DischargeGaps(missing_days=1, missing_bins=2, imported_hours=3)
            },
        )

        assert out[_A] == ShadowGaugeOutcome(
            reason="ok",
            discharge_missing_days=1,
            discharge_missing_bins=2,
            discharge_imported_hours=3,
        )
        assert out[_B].discharge_missing_days is None

    def test_stored_member_carries_its_degraded_label(self) -> None:
        out = group_member_outcomes(
            [_A, _B],
            results={_A, _B},
            stored={_A, _B},
            discharge_gaps={
                _A: DischargeGaps(degraded=DegradedInput.NEWEST_BIN),
                _B: DischargeGaps(degraded=DegradedInput.NONE),
            },
        )

        assert out[_A].degraded_input is DegradedInput.NEWEST_BIN
        assert out[_A].to_json()["degraded_input"] is True
        assert out[_A].to_json()["degraded_newest"] == "newest_bin"
        assert out[_B].to_json()["degraded_input"] is False
        assert out[_B].to_json()["degraded_newest"] == "none"

    def test_a_member_without_the_label_reads_as_null(self) -> None:
        out = group_member_outcomes([_A], results={_A}, stored={_A})

        assert out[_A].to_json()["degraded_input"] is None

    def test_input_issue_keeps_reason_and_category(self) -> None:
        issue = GroupMemberInputIssue(
            station_id=_A,
            reason=GroupMemberInputReason.WEATHER_EXPIRED,
            detail="late_icon_cycle",
        )

        out = group_member_outcomes([_A, _B], issues=[issue], results={_B}, stored={_B})

        assert out[_A] == ShadowGaugeOutcome(
            reason=GroupMemberInputReason.WEATHER_EXPIRED, detail="late_icon_cycle"
        )

    def test_rejected_or_not_admitted_is_qc_rejected(self) -> None:
        out = group_member_outcomes([_A, _B], rejected={_A}, results={_B})

        assert {sid: o.reason for sid, o in out.items()} == {
            _A: "qc_rejected",
            _B: "qc_rejected",
        }

    def test_no_result_at_all_is_model_failure(self) -> None:
        out = group_member_outcomes([_A, _B])

        assert {o.reason for o in out.values()} == {"model_failure"}

    def test_missing_from_a_partial_batch_is_model_dropped(self) -> None:
        out = group_member_outcomes([_A, _B], results={_B}, stored={_B})

        assert out[_A].reason == "model_dropped"


class TestShadowIssueDetail:
    def test_all_stored_is_ok_keyed_by_station_code(self) -> None:
        status, detail = shadow_issue_detail(
            _CODES,
            {
                _A: ShadowGaugeOutcome(reason="ok", icon_filled_days=1),
                _B: ShadowGaugeOutcome(reason="ok", icon_filled_days=2),
            },
        )

        assert status is PipelineHealthStatus.OK
        no_gaps = {
            "discharge_missing_days": None,
            "discharge_missing_bins": None,
            "discharge_imported_hours": None,
            "degraded_input": None,
            "degraded_newest": None,
        }
        assert detail == {
            "2056": {"reason": "ok", "detail": None, "icon_filled_days": 1, **no_gaps},
            "2099": {"reason": "ok", "detail": None, "icon_filled_days": 2, **no_gaps},
        }

    def test_discharge_counts_are_written_with_the_issue_detail(self) -> None:
        _, detail = shadow_issue_detail(
            _CODES,
            {
                _A: ShadowGaugeOutcome(
                    reason="ok",
                    icon_filled_days=1,
                    discharge_missing_days=2,
                    discharge_missing_bins=3,
                    discharge_imported_hours=40,
                ),
                _B: ShadowGaugeOutcome(reason="ok"),
            },
        )

        assert detail["2056"] == {  # type: ignore[index]
            "reason": "ok",
            "detail": None,
            "icon_filled_days": 1,
            "discharge_missing_days": 2,
            "discharge_missing_bins": 3,
            "discharge_imported_hours": 40,
            "degraded_input": None,
            "degraded_newest": None,
        }

    def test_one_failed_gauge_is_a_warning_with_the_enum_value(self) -> None:
        status, detail = shadow_issue_detail(
            _CODES,
            {
                _A: ShadowGaugeOutcome(reason="ok"),
                _B: ShadowGaugeOutcome(
                    reason=GroupMemberInputReason.MISSING_REQUIRED_TARGET,
                    detail="past_discharge",
                ),
            },
        )

        assert status is PipelineHealthStatus.WARNING
        assert detail["2099"] == {
            "reason": "missing_required_target",
            "detail": "past_discharge",
            "icon_filled_days": None,
            "discharge_missing_days": None,
            "discharge_missing_bins": None,
            "discharge_imported_hours": None,
            "degraded_input": None,
            "degraded_newest": None,
        }

    def test_an_expected_member_without_outcome_is_model_failure(self) -> None:
        status, detail = shadow_issue_detail(
            _CODES, {_A: ShadowGaugeOutcome(reason="ok")}
        )

        assert status is PipelineHealthStatus.WARNING
        assert detail["2099"]["reason"] == "model_failure"  # type: ignore[index]

    def test_no_expected_member_is_a_warning(self) -> None:
        assert shadow_issue_detail({}, {}) == (PipelineHealthStatus.WARNING, {})


class TestShadowIssueLedger:
    _M = ModelId("shadow")
    _ISSUE = datetime(2026, 12, 17, 6, tzinfo=UTC)

    def _active(self) -> ShadowIssueLedger:
        ledger = ShadowIssueLedger(ensure_utc(self._ISSUE))
        ledger.expect({self._M: _CODES})
        return ledger

    def test_inactive_ledger_changes_no_time_and_writes_nothing(self) -> None:
        ledger = ShadowIssueLedger(None)
        other = ensure_utc(_utc(17, 7, 12))
        ledger.expect({self._M: _CODES})
        ledger.record(self._M, {_A: ShadowGaugeOutcome(reason="ok")})

        assert ledger.stamp(other) == other
        assert ledger.fetch_time(other) == other
        assert ledger.records() == []

    def test_active_ledger_stamps_the_issue_and_fetches_6h_later(self) -> None:
        ledger = self._active()
        other = ensure_utc(_utc(17, 7, 12))

        assert ledger.stamp(other) == self._ISSUE
        assert ledger.fetch_time(other) == self._ISSUE + timedelta(hours=6)

    @pytest.mark.parametrize(
        ("resolved_hour", "fallback_used", "source"),
        [
            (6, True, NwpCycleSource.PRIMARY),
            (0, True, NwpCycleSource.FALLBACK),
            (12, False, NwpCycleSource.PRIMARY),
        ],
    )
    def test_cycle_source(
        self, resolved_hour: int, fallback_used: bool, source: NwpCycleSource
    ) -> None:
        resolved = ensure_utc(_utc(17, resolved_hour))

        assert (
            self._active().cycle_source(resolved, fallback_used=fallback_used) is source
        )

    def test_inactive_cycle_source_keeps_the_fallback_fact(self) -> None:
        resolved = ensure_utc(self._ISSUE)

        assert (
            ShadowIssueLedger(None).cycle_source(resolved, fallback_used=True)
            is NwpCycleSource.FALLBACK
        )

    def test_a_later_failure_never_overwrites_a_stored_member(self) -> None:
        ledger = self._active()
        ledger.record(self._M, {_A: ShadowGaugeOutcome(reason="ok")})
        ledger.record(
            self._M,
            {
                _A: ShadowGaugeOutcome(reason="model_failure"),
                _B: ShadowGaugeOutcome(reason="model_failure"),
            },
        )
        ledger.record(ModelId("not-expected"), {_A: ShadowGaugeOutcome(reason="ok")})

        [(model_id, status, detail)] = ledger.records()

        assert model_id == self._M
        assert status is PipelineHealthStatus.WARNING
        assert detail["2056"]["reason"] == "ok"  # type: ignore[index]
        assert detail["2099"]["reason"] == "model_failure"  # type: ignore[index]

    def test_fail_all_marks_every_expected_member(self) -> None:
        ledger = self._active()
        ledger.fail_all("nwp_fetch_failed")

        [(_, status, detail)] = ledger.records()

        assert status is PipelineHealthStatus.WARNING
        assert {g["reason"] for g in detail.values()} == {"nwp_fetch_failed"}  # type: ignore[index]


class TestRecordRunCarriesDischargeCounts:
    def test_metadata_counts_reach_the_stored_outcome(self) -> None:
        from types import SimpleNamespace

        ledger = ShadowIssueLedger(ensure_utc(_utc(17, 6)))
        model = ModelId("shadow")
        ledger.expect({model: _CODES})
        metadata = OperationalInputMetadata(
            warm_up_source=WarmUpSource.COLD_START,
            warm_up_state_age_hours=None,
            observation_staleness_hours=None,
            nwp_age_hours=0.0,
            observation_qc_coverage=ObservationQcCoverage.ALL_CHECKED,
            icon_filled_days=1,
            discharge_missing_days=2,
            discharge_missing_bins=1,
            discharge_imported_hours=5,
            degraded_input=DegradedInput.NEWEST_DAY,
        )
        outcome = SimpleNamespace(unavailable_members=(), rejected=(), results={_A: 1})
        admitted = {_A: SimpleNamespace(forecasts=[object()])}

        ledger.record_run(
            model,
            [_A, _B],
            outcome,  # type: ignore[arg-type]
            admitted,  # type: ignore[arg-type]
            {_A: metadata},
        )
        [(_, _, detail)] = ledger.records()

        assert detail["2056"] == {  # type: ignore[index]
            "reason": "ok",
            "detail": None,
            "icon_filled_days": 1,
            "discharge_missing_days": 2,
            "discharge_missing_bins": 1,
            "discharge_imported_hours": 5,
            "degraded_input": True,
            "degraded_newest": "newest_day",
        }
