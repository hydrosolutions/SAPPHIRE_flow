"""Plan 805 A5b: the nominal issue of an all-shadow forecast run and its
`SHADOW_ISSUE` record (expected members minus members with a stored forecast)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Literal

from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import NwpCycleSource, PipelineHealthStatus
from sapphire_flow.types.group_input import GroupMemberInputReason

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Mapping

    from sapphire_flow.services.operational_inputs import (
        DegradedInput,
        OperationalInputMetadata,
    )
    from sapphire_flow.services.run_group_forecast import (
        GroupForecastOutcome,
        GroupInputAssembly,
    )
    from sapphire_flow.services.run_station_forecast import StationForecastResult
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.group_input import (
        GroupMemberInputIssue,
        InputFailureDetail,
    )
    from sapphire_flow.types.ids import ModelId, StationId

SHADOW_CYCLE = timedelta(hours=6)

ShadowOutcomeReason = Literal[
    "ok", "model_failure", "model_dropped", "qc_rejected", "nwp_fetch_failed"
]


@dataclass(frozen=True, kw_only=True, slots=True)
class ShadowGaugeOutcome:
    reason: ShadowOutcomeReason | GroupMemberInputReason
    detail: InputFailureDetail | None = None
    icon_filled_days: int | None = None
    discharge_missing_days: int | None = None
    discharge_missing_bins: int | None = None
    discharge_imported_hours: int | None = None
    degraded_input: DegradedInput | None = None

    def to_json(self) -> dict[str, object]:
        reason = self.reason
        return {
            "reason": reason.value
            if isinstance(reason, GroupMemberInputReason)
            else reason,
            "detail": self.detail,
            "icon_filled_days": self.icon_filled_days,
            "discharge_missing_days": self.discharge_missing_days,
            "discharge_missing_bins": self.discharge_missing_bins,
            "discharge_imported_hours": self.discharge_imported_hours,
            # true when the newest 3 h bin or CET day was absent (tier 2); null on a
            # record written before A10f or a path without the sub-daily assembly.
            "degraded_input": None
            if self.degraded_input is None
            else self.degraded_input.degraded,
            "degraded_newest": None
            if self.degraded_input is None
            else self.degraded_input.value,
        }


@dataclass(frozen=True, kw_only=True, slots=True)
class DischargeGaps:
    """Plan 805 A10b counts of one gauge-issue (sub-daily path)."""

    missing_days: int | None = None
    missing_bins: int | None = None
    imported_hours: int | None = None
    degraded: DegradedInput | None = None


def _floor_to_cycle(t: UtcDatetime) -> UtcDatetime:
    return ensure_utc(
        t.replace(hour=t.hour - t.hour % 6, minute=0, second=0, microsecond=0)
    )


def shadow_issue_time(cycle_time: str | None, scheduled_start: object) -> UtcDatetime:
    """The stored `issued_at`: an explicit `cycle_time` (read as UTC, as
    `_resolve_cycle_time` does; on a 6 h boundary), else
    `floor(scheduled_start, 6 h) - 6 h`."""
    if cycle_time is not None:
        issue = ensure_utc(datetime.fromisoformat(cycle_time).replace(tzinfo=UTC))
        if issue != _floor_to_cycle(issue):
            raise ConfigurationError(
                f"shadow run cycle_time {cycle_time!r} is not on a 6 h boundary "
                "(00, 06, 12 or 18 UTC)"
            )
        return issue
    if isinstance(scheduled_start, str):
        scheduled_start = datetime.fromisoformat(scheduled_start)
    if not isinstance(scheduled_start, datetime) or scheduled_start.tzinfo is None:
        raise ConfigurationError(
            "a shadow run without cycle_time needs the flow run's tz-aware "
            "scheduled start time"
        )
    # A plain UTC datetime: Prefect's own DateTime subclass loses its zone in
    # `replace`.
    start = ensure_utc(datetime.fromtimestamp(scheduled_start.timestamp(), tz=UTC))
    return ensure_utc(_floor_to_cycle(start) - SHADOW_CYCLE)


def group_member_outcomes(
    member_ids: Iterable[StationId],
    *,
    issues: Iterable[GroupMemberInputIssue] = (),
    rejected: Collection[StationId] = (),
    results: Collection[StationId] = (),
    stored: Collection[StationId] = (),
    filled_days: Mapping[StationId, int | None] | None = None,
    discharge_gaps: Mapping[StationId, DischargeGaps] | None = None,
) -> dict[StationId, ShadowGaugeOutcome]:
    """One outcome per member: `ok` if stored, else the input issue, else
    `qc_rejected` (rejected or not admitted), `model_failure` (no result at all)
    or `model_dropped` (missing from a partial batch)."""
    by_station = {issue.station_id: issue for issue in issues}
    filled = filled_days or {}
    gaps = discharge_gaps or {}

    def outcome(sid: StationId) -> ShadowGaugeOutcome:
        gap = gaps.get(sid, DischargeGaps())

        def made(
            reason: ShadowOutcomeReason | GroupMemberInputReason,
            detail: InputFailureDetail | None = None,
        ) -> ShadowGaugeOutcome:
            return ShadowGaugeOutcome(
                reason=reason,
                detail=detail,
                icon_filled_days=filled.get(sid),
                discharge_missing_days=gap.missing_days,
                discharge_missing_bins=gap.missing_bins,
                discharge_imported_hours=gap.imported_hours,
                degraded_input=gap.degraded,
            )

        if sid in stored:
            return made("ok")
        issue = by_station.get(sid)
        if issue is not None:
            return made(issue.reason, issue.detail)
        if sid in rejected or sid in results:
            return made("qc_rejected")
        if not results:
            return made("model_failure")
        return made("model_dropped")

    return {sid: outcome(sid) for sid in member_ids}


def shadow_issue_detail(
    expected_codes: Mapping[StationId, str],
    outcomes: Mapping[StationId, ShadowGaugeOutcome],
) -> tuple[PipelineHealthStatus, dict[str, object]]:
    """Status and detail keyed by station code; an expected member with no
    recorded outcome never got a result (an assembly exception or a skipped
    group): `model_failure`."""
    gauges = {
        sid: outcomes.get(sid, ShadowGaugeOutcome(reason="model_failure"))
        for sid in expected_codes
    }
    healthy = bool(gauges) and all(o.reason == "ok" for o in gauges.values())
    status = PipelineHealthStatus.OK if healthy else PipelineHealthStatus.WARNING
    return status, {expected_codes[sid]: o.to_json() for sid, o in gauges.items()}


class ShadowIssueLedger:
    """Per-run state of an all-shadow run: its nominal issue and each expected
    member's outcome. Inactive (`issue` None: every other run) it changes no
    time, records nothing and yields no record."""

    def __init__(self, issue: UtcDatetime | None) -> None:
        self.issue = issue
        self._expected: dict[ModelId, dict[StationId, str]] = {}
        self._outcomes: dict[ModelId, dict[StationId, ShadowGaugeOutcome]] = {}

    def stamp(self, other: UtcDatetime) -> UtcDatetime:
        """The run's own cycle time: the nominal issue, else `other`."""
        return other if self.issue is None else self.issue

    def fetch_time(self, other: UtcDatetime) -> UtcDatetime:
        """The NWP "now": issue + 6 h, so the walk-back skips that too-recent
        slot and resolves the issue cycle; else `other`."""
        return other if self.issue is None else ensure_utc(self.issue + SHADOW_CYCLE)

    def cycle_source(
        self, resolved: UtcDatetime, *, fallback_used: bool
    ) -> NwpCycleSource:
        """A shadow fetch always walks back one slot, so resolved == issue is
        PRIMARY; otherwise the adapter's fallback fact decides."""
        if self.issue is not None and resolved == self.issue:
            return NwpCycleSource.PRIMARY
        return NwpCycleSource.FALLBACK if fallback_used else NwpCycleSource.PRIMARY

    def expect(self, expected: Mapping[ModelId, Mapping[StationId, str]]) -> None:
        if self.issue is None:
            return
        self._expected = {mid: dict(codes) for mid, codes in expected.items()}
        self._outcomes = {mid: {} for mid in expected}

    def record(
        self, model_id: ModelId, outcomes: Mapping[StationId, ShadowGaugeOutcome]
    ) -> None:
        """A later failure never overwrites a member already stored (`ok`)."""
        ledger = self._outcomes.get(model_id)
        if ledger is None:
            return
        ledger.update(
            (sid, outcome)
            for sid, outcome in outcomes.items()
            if sid not in ledger or ledger[sid].reason != "ok"
        )

    def record_assembly(
        self,
        model_id: ModelId,
        member_ids: Iterable[StationId],
        assembly: GroupInputAssembly,
    ) -> None:
        """The assembly's member issues, else `model_failure` until the stored
        results are recorded (covers every later exception path)."""
        self.record(
            model_id,
            group_member_outcomes(member_ids, issues=assembly.unavailable_members),
        )

    def record_run(
        self,
        model_id: ModelId,
        member_ids: Iterable[StationId],
        outcome: GroupForecastOutcome,
        admitted: Mapping[StationId, StationForecastResult],
        metadata: Mapping[StationId, OperationalInputMetadata],
    ) -> None:
        """Member outcomes once a group's admitted results are stored."""
        self.record(
            model_id,
            group_member_outcomes(
                member_ids,
                issues=outcome.unavailable_members,
                rejected={payload.station_id for payload in outcome.rejected},
                results=outcome.results.keys(),
                stored={sid for sid, result in admitted.items() if result.forecasts},
                filled_days={sid: m.icon_filled_days for sid, m in metadata.items()},
                discharge_gaps={
                    sid: DischargeGaps(
                        missing_days=m.discharge_missing_days,
                        missing_bins=m.discharge_missing_bins,
                        imported_hours=m.discharge_imported_hours,
                        degraded=m.degraded_input,
                    )
                    for sid, m in metadata.items()
                },
            ),
        )

    def fail_all(self, reason: ShadowOutcomeReason) -> None:
        for model_id, codes in self._expected.items():
            self.record(
                model_id, dict.fromkeys(codes, ShadowGaugeOutcome(reason=reason))
            )

    def records(
        self,
    ) -> list[tuple[ModelId, PipelineHealthStatus, dict[str, object]]]:
        if self.issue is None:
            return []
        return [
            (model_id, *shadow_issue_detail(codes, self._outcomes[model_id]))
            for model_id, codes in self._expected.items()
        ]
