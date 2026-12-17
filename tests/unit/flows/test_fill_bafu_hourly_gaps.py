from __future__ import annotations

import pytest

from sapphire_flow.exceptions import ConfigurationError
from sapphire_flow.flows.fill_bafu_hourly_gaps import fill_bafu_hourly_gaps_flow
from sapphire_flow.services.bafu_hourly_gap_fill import (
    FlaggedGate,
    GapFillError,
    RunOutcome,
    WriteMode,
)
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import (
    ObservationSource,
    PipelineCheckType,
    PipelineHealthStatus,
)
from tests.fakes.fake_stores import FakePipelineHealthStore, FakeStationGroupStore
from tests.unit.services.test_bafu_hourly_gap_fill import (
    END,
    FULL,
    GAPPED,
    Rig,
    december_file,
    month_file,
)


class Harness:
    def __init__(self, rig: Rig, group_name: str = "bafu-subdaily-shadow") -> None:
        self.rig = rig
        self.group_name = group_name
        self.groups = FakeStationGroupStore()
        self.groups.store_group(rig.group)
        self.health = FakePipelineHealthStore()

    def run(self, **kwargs: object):  # noqa: ANN201
        return fill_bafu_hourly_gaps_flow(
            group_name=self.group_name,
            until=END,
            deps=self.rig.deps(END),
            group_store=self.groups,
            pipeline_health_store=self.health,
            clock=lambda: ensure_utc(END),
            **kwargs,  # pyright: ignore[reportArgumentType]
        )

    def records(self):  # noqa: ANN201
        return self.health.fetch_recent(PipelineCheckType.BAFU_HOURLY_GAP_FILL)


def seeded_rig() -> Rig:
    rig = Rig()
    rig.seed(GAPPED)
    rig.files({"202612": december_file(FULL)})
    return rig


class TestFlow:
    def test_defaults_to_a_dry_run_that_still_records_what_it_found(self) -> None:
        harness = Harness(seeded_rig())

        report = harness.run()

        assert report.outcome is RunOutcome.DRY_RUN
        assert harness.rig.stored(ObservationSource.MANUAL_IMPORT) == []
        (record,) = harness.records()
        assert record.status is PipelineHealthStatus.OK
        assert record.subject == "bafu-subdaily-shadow"
        assert record.detail["mode"] == "dry_run"
        assert record.detail["gauges"]["2016"]["filled"] == 1  # pyright: ignore[reportIndexIssue]

    def test_apply_writes_and_records_the_summary_per_gauge(self) -> None:
        harness = Harness(seeded_rig())

        harness.run(mode=WriteMode.APPLY)

        assert len(harness.rig.stored(ObservationSource.MANUAL_IMPORT)) == 1
        (record,) = harness.records()
        assert record.detail["outcome"] == "applied"
        assert record.detail["gauges"]["2016"] == {  # pyright: ignore[reportIndexIssue]
            "status": "processed",
            "holes": 1,
            "filled": 1,
            "still_missing": 0,
            "flagged": 0,
            "unchecked": 0,
            "unjudged": 0,
            "flagged_by_rule": {},
            "first_live": "2026-12-10T08:10:00+00:00",
        }

    def test_a_refused_gauge_is_a_warning_and_writes_nothing(self) -> None:
        rig = Rig(gauge=2251)
        rig.seed(GAPPED)
        rig.files({"202612": december_file(FULL, gauge=2251)})
        harness = Harness(rig)

        harness.run(mode=WriteMode.APPLY)

        assert rig.stored(ObservationSource.MANUAL_IMPORT) == []
        (record,) = harness.records()
        assert record.status is PipelineHealthStatus.WARNING

    def test_a_flagged_gate_refusal_is_a_warning(self) -> None:
        rig = Rig()
        rig.seed(GAPPED)
        rig.files({"202612": month_file_with_jump()})
        harness = Harness(rig)

        report = harness.run(mode=WriteMode.APPLY)

        assert report.outcome is RunOutcome.REFUSED_FLAGGED_ABOVE_THRESHOLD
        assert harness.records()[0].status is PipelineHealthStatus.WARNING

    def test_allowing_the_gate_applies_despite_flagged_rows(self) -> None:
        rig = Rig()
        rig.seed(GAPPED)
        rig.files({"202612": month_file_with_jump()})
        harness = Harness(rig)

        report = harness.run(
            mode=WriteMode.APPLY,
            allow_flagged_above_threshold=FlaggedGate.ALLOW_ABOVE_THRESHOLD,
        )

        assert report.outcome is RunOutcome.APPLIED

    def test_an_unreadable_file_is_recorded_as_critical_and_fails_the_run(
        self,
    ) -> None:
        rig = seeded_rig()
        rig.files({"202612": december_file(FULL)[:-8]})
        harness = Harness(rig)

        with pytest.raises(GapFillError):
            harness.run(mode=WriteMode.APPLY)

        (record,) = harness.records()
        assert record.status is PipelineHealthStatus.CRITICAL
        assert rig.stored(ObservationSource.MANUAL_IMPORT) == []
        assert record.detail["committed_gauges"] == []

    def test_deployment_parameters_are_parsed_to_enums_not_truthy_strings(self) -> None:
        from prefect.exceptions import ParameterTypeError

        parsed = fill_bafu_hourly_gaps_flow.validate_parameters(
            {
                "mode": "apply",
                "allow_flagged_above_threshold": "allow_above_threshold",
            }
        )
        assert parsed["mode"] is WriteMode.APPLY
        assert (
            parsed["allow_flagged_above_threshold"] is FlaggedGate.ALLOW_ABOVE_THRESHOLD
        )
        with pytest.raises(ParameterTypeError):
            fill_bafu_hourly_gaps_flow.validate_parameters({"mode": "true"})

    def test_an_unknown_group_is_a_configuration_error(self) -> None:
        harness = Harness(seeded_rig(), group_name="no-such-group")
        with pytest.raises(ConfigurationError, match="no-such-group"):
            harness.run()

    def test_a_gauge_code_outside_the_group_fails_fast(self) -> None:
        harness = Harness(seeded_rig())
        with pytest.raises(ConfigurationError, match="9999"):
            harness.run(gauge_codes=["2016", "9999"])
        assert harness.rig.fetcher.calls == []

    def test_gauge_codes_and_since_restrict_the_run(self) -> None:
        from tests.unit.services.test_bafu_hourly_gap_fill import utc

        harness = Harness(seeded_rig())

        restricted = harness.run(gauge_codes=["2016"], since=utc(2026, 12, 1))
        after_the_hole = harness.run(since=utc(2026, 12, 10, 13))

        assert [g.code for g in restricted.gauges] == ["2016"]
        assert restricted.filled == 1
        assert after_the_hole.filled == 0

    def test_since_not_before_until_is_a_configuration_error(self) -> None:
        from tests.unit.services.test_bafu_hourly_gap_fill import utc

        with pytest.raises(ConfigurationError, match="since"):
            Harness(seeded_rig()).run(since=utc(2026, 12, 11))


def month_file_with_jump() -> bytes:
    from tests.unit.services.test_bafu_hourly_gap_fill import file_row, utc

    return month_file(file_row(2016, utc(2026, 12, 10, 11), 5000.0))
