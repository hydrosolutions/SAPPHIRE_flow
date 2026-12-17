from __future__ import annotations

import gzip
import math
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from itertools import count
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

import pytest
from structlog.testing import capture_logs

from sapphire_flow.config.qc_rules import resolve_qc_rules
from sapphire_flow.exceptions import ConfigurationError, TenantIsolationError
from sapphire_flow.services.bafu_hourly import FetchResponse
from sapphire_flow.services.bafu_hourly_gap_fill import (
    HOURLY_HISTORY_START,
    FlaggedGate,
    GapFillDeps,
    GapFillError,
    GapFillReport,
    GaugeReport,
    GaugeStatus,
    QcNotSettledError,
    RunOutcome,
    UncheckedPolicy,
    WriteMode,
    fill_hourly_gaps,
    first_live_row,
    hole_hours,
)
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.domain import QcRuleSet
from sapphire_flow.types.enums import ObservationSource, QcStatus
from sapphire_flow.types.ids import StationGroupId, StationId, TenantId
from sapphire_flow.types.observation import (
    Observation,
    RawObservation,
    RawObservationWriteResult,
)
from sapphire_flow.types.observation_read import ObservationReadPurpose
from sapphire_flow.types.station import StationGroup
from sapphire_flow.types.write_principal import WritePrincipal
from tests.conftest import make_station_config
from tests.fakes.fake_stores import (
    FakeClimBaselineStore,
    FakeObservationStore,
    FakeStationStore,
    FakeTenantStore,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

HEADER = (
    "station_name,station_latitude,station_longitude,parameter_name,ts_name,"
    "unit_name,unit_symbol,station_no,station_id,timestamp,value,release_state"
)
TEN_MIN = timedelta(minutes=10)
HOUR = timedelta(hours=1)
LITRE_LABELLED = frozenset({"2206", "2251", "2252", "2414"})


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


def file_row(gauge: int, stamp: datetime, value: float, unit: str = "m3/s") -> str:
    head = f"X,46.0,7.0,Q,StundeMittel,Abfluss,{unit},{gauge},{gauge}"
    return f"{head},{stamp:%Y-%m-%dT%H:%M:%SZ},{value},3"


def month_file(*rows: str) -> bytes:
    return gzip.compress(("\n".join([HEADER, *rows]) + "\n").encode())


class FakeFetcher:
    """Month files by `YYYYMM`; a missing month is a 404."""

    def __init__(self, files: dict[str, bytes]) -> None:
        self.files = files
        self.calls: list[str] = []

    def get(self, url: str) -> FetchResponse:
        self.calls.append(url)
        content = self.files.get(url.rsplit("_", 1)[-1][:6])
        if content is None:
            return FetchResponse(status=404, content=b"")
        return FetchResponse(status=200, content=content)


def live_series(
    start: datetime,
    end: datetime,
    *,
    drop: set[datetime] = frozenset(),  # type: ignore[assignment]
) -> list[tuple[datetime, float]]:
    """10-minute readings with a smooth ramp, so QC passes; `drop` removes stamps."""
    out: list[tuple[datetime, float]] = []
    t = start
    while t <= end:
        if t not in drop:
            out.append((t, 10.0 + (t - start).total_seconds() / 3600.0 * 0.1))
        t += TEN_MIN
    return out


def hour_mean(series: list[tuple[datetime, float]], hour_end: datetime) -> float:
    window = [v for t, v in series if hour_end - HOUR < t <= hour_end]
    return sum(window) / len(window)


class FakeUpdatingStore(FakeObservationStore):
    """A store whose upsert reports that it UPDATED the rows it was given."""

    def store_raw_observations_detailed(
        self, observations: list[RawObservation]
    ) -> RawObservationWriteResult:
        ids = super().store_raw_observations_detailed(observations).written_ids
        return RawObservationWriteResult(written_ids=ids, updated_ids=ids)


class FakeStaleReader(FakeObservationStore):
    def update_qc_batch_if_current(self, updates, qc_rule_version=None) -> bool:  # type: ignore[no-untyped-def]  # noqa: ANN001
        return False


class FakeStaleStore(FakeObservationStore):
    """Its QC-context reader always reports the stored data changed meanwhile."""

    def qc_context_reader(self) -> FakeObservationStore:
        reader = FakeStaleReader(purpose=ObservationReadPurpose.QC_CONTEXT)
        reader._observations = self._observations  # noqa: SLF001
        return reader


class SpyStore(FakeObservationStore):
    def __init__(self) -> None:
        super().__init__()
        self.reads: list[tuple[datetime, datetime]] = []

    def fetch_observations(self, station_id, parameter, start, end, **kw):  # type: ignore[no-untyped-def]  # noqa: ANN001, ANN003, ANN201
        self.reads.append((start, end))
        return super().fetch_observations(station_id, parameter, start, end, **kw)


NO_RULES = QcRuleSet(version="none", rules=())


@dataclass
class Rig:
    gauge: int = 2016
    code: str | None = None
    store: FakeObservationStore = field(default_factory=FakeObservationStore)
    qc_rules: QcRuleSet | None = None

    def __post_init__(self) -> None:
        self.station = make_station_config(code=self.code or str(self.gauge))
        self.stations = FakeStationStore()
        self.stations.store_station(self.station)
        self.observations = self.store
        self.group = StationGroup(
            id=StationGroupId(uuid4()),
            name="bafu-subdaily-shadow",
            station_ids=frozenset({self.station.id}),
            created_at=ensure_utc(utc(2026, 1, 1)),
            tenant_id=self.station.tenant_id,
        )
        self.fetcher = FakeFetcher({})
        self.principal: WritePrincipal | None = None
        self._ids = count(1)

    def seed(
        self,
        series: list[tuple[datetime, float]],
        *,
        source: ObservationSource = ObservationSource.MEASURED,
        status: QcStatus = QcStatus.QC_PASSED,
    ) -> None:
        raws = [
            RawObservation(
                station_id=self.station.id,
                timestamp=ensure_utc(t),
                parameter="discharge",
                value=v,
                source=source,
            )
            for t, v in series
        ]
        for oid in self.observations.store_raw_observations(raws):
            self.observations.update_qc(oid, status, [])

    def files(self, files: dict[str, bytes]) -> None:
        self.fetcher = FakeFetcher(files)

    def deps(self, now: datetime) -> GapFillDeps:
        return GapFillDeps(
            stations=self.stations,
            observations=self.observations,
            baselines=FakeClimBaselineStore(),
            tenants=FakeTenantStore(),
            audit=None,
            qc_rules=self.qc_rules or resolve_qc_rules()[0],
            fetcher=self.fetcher,
            clock=lambda: ensure_utc(now),
            sleep=lambda _s: None,
            new_id=lambda: UUID(int=next(self._ids)),
            write_scope=self.write_scope,
            principal=self.principal,
        )

    @contextmanager
    def write_scope(self) -> Iterator[FakeObservationStore]:
        """A transaction: what was written is undone if the body raises."""
        before = dict(self.observations._observations)  # noqa: SLF001
        try:
            yield self.observations
        except BaseException:
            self.observations._observations.clear()  # noqa: SLF001
            self.observations._observations.update(before)  # noqa: SLF001
            raise

    def run(
        self,
        *,
        until: datetime,
        mode: WriteMode = WriteMode.DRY_RUN,
        gate: FlaggedGate = FlaggedGate.ENFORCE,
        unchecked: UncheckedPolicy = UncheckedPolicy.REFUSE,
        excluded: frozenset[str] = LITRE_LABELLED,
        since: datetime = HOURLY_HISTORY_START,
        gauge_codes: frozenset[str] | None = None,
    ):  # noqa: ANN201
        return fill_hourly_gaps(
            self.group,
            self.deps(until),
            until=ensure_utc(until),
            mode=mode,
            gate=gate,
            unchecked=unchecked,
            excluded_gauges=excluded,
            since=since,
            gauge_codes=gauge_codes,
        )

    def stored(self, source: ObservationSource | None = None) -> list[Observation]:
        rows = self.observations.fetch_observations(
            self.station.id,
            "discharge",
            ensure_utc(utc(2000, 1, 1)),
            ensure_utc(utc(2100, 1, 1)),
        )
        return [r for r in rows if source is None or r.source is source]


# A live record from 08:10 on 2026-12-10; the hour ending 12:00 loses three readings.
START = utc(2026, 12, 10, 8, 10)
END = utc(2026, 12, 10, 20, 0)
HOLE_HOUR = utc(2026, 12, 10, 12)
FULL = live_series(START, END)
GAPPED = live_series(
    START, END, drop={utc(2026, 12, 10, 11, 20), utc(2026, 12, 10, 11, 30)}
)


def december_file(series: list[tuple[datetime, float]], gauge: int = 2016) -> bytes:
    """START-stamped hourly means: the row stamped s is the mean over (s, s + 1 h]."""
    stamps = [
        utc(2026, 12, 10, 8) + k * HOUR
        for k in range(12)  # the hours ending 09:00 .. 20:00
    ]
    return month_file(
        *(file_row(gauge, s, hour_mean(series, s + HOUR)) for s in stamps)
    )


class TestStampConvention:
    def test_hour_ending_h_is_the_file_row_stamped_an_hour_earlier(self) -> None:
        rig = Rig()
        rig.seed(GAPPED)
        rig.files({"202612": december_file(FULL)})

        report = rig.run(until=END, mode=WriteMode.APPLY)

        (filled,) = rig.stored(ObservationSource.MANUAL_IMPORT)
        assert filled.timestamp == HOLE_HOUR
        assert filled.value == pytest.approx(hour_mean(FULL, HOLE_HOUR))
        assert filled.value != pytest.approx(hour_mean(FULL, HOLE_HOUR + HOUR))
        assert report.filled == 1

    def test_filled_row_is_manual_import_discharge_in_cubic_metres(self) -> None:
        rig = Rig()
        rig.seed(GAPPED)
        rig.files({"202612": december_file(FULL)})
        rig.run(until=END, mode=WriteMode.APPLY)
        (filled,) = rig.stored(ObservationSource.MANUAL_IMPORT)
        assert (filled.parameter, filled.source) == (
            "discharge",
            ObservationSource.MANUAL_IMPORT,
        )


class TestMonthSeam:
    def test_hour_ending_midnight_on_the_first_comes_from_the_previous_month(
        self,
    ) -> None:
        start = utc(2026, 11, 30, 22, 10)
        end = utc(2026, 12, 1, 3, 0)
        seam = utc(2026, 12, 1, 0)
        series = live_series(start, end)
        gapped = live_series(
            start,
            end,
            drop={
                utc(2026, 11, 30, 23, 20),
                utc(2026, 11, 30, 23, 30),
                utc(2026, 12, 1, 1, 20),
                utc(2026, 12, 1, 1, 30),
            },
        )
        december_hole = utc(2026, 12, 1, 2)
        rig = Rig()
        rig.seed(gapped)
        rig.files(
            {
                "202611": month_file(
                    file_row(2016, utc(2026, 11, 30, 23), hour_mean(series, seam))
                ),
                # The row stamped 00:00 on the 1st is the hour ending 01:00, not
                # 00:00 (a trap: it must not fill the seam hour).
                "202612": month_file(
                    file_row(2016, seam, 999.0),
                    file_row(
                        2016, utc(2026, 12, 1, 1), hour_mean(series, december_hole)
                    ),
                ),
            }
        )

        rig.run(until=end, mode=WriteMode.APPLY)

        filled = {
            r.timestamp: r.value for r in rig.stored(ObservationSource.MANUAL_IMPORT)
        }
        assert filled == {
            seam: pytest.approx(hour_mean(series, seam)),
            december_hole: pytest.approx(hour_mean(series, december_hole)),
        }
        assert len(rig.fetcher.calls) == 2

    def test_unpublished_month_leaves_the_hour_missing(self) -> None:
        rig = Rig()
        rig.seed(GAPPED)
        rig.files({})
        report = rig.run(until=END, mode=WriteMode.APPLY)
        assert rig.stored(ObservationSource.MANUAL_IMPORT) == []
        assert report.months_unpublished == ("2026-12",)
        assert report.gauges[0].still_missing == 1


class TestPresentHourRule:
    def test_five_live_readings_leave_the_hour_untouched(self) -> None:
        rig = Rig()
        rig.seed(
            live_series(START, END, drop={utc(2026, 12, 10, 11, 30)})
        )  # 5 of 6 in (11:00, 12:00]
        rig.files({"202612": december_file(FULL)})
        report = rig.run(until=END, mode=WriteMode.APPLY)
        assert rig.stored(ObservationSource.MANUAL_IMPORT) == []
        assert report.filled == 0

    def test_four_live_readings_are_filled(self) -> None:
        rig = Rig()
        rig.seed(GAPPED)  # 4 of 6 in (11:00, 12:00]
        rig.files({"202612": december_file(FULL)})
        report = rig.run(until=END, mode=WriteMode.APPLY)
        assert report.filled == 1

    def test_a_manual_import_row_on_the_hour_leaves_it_untouched(self) -> None:
        rig = Rig()
        rig.seed(GAPPED)
        rig.seed([(HOLE_HOUR, 42.0)], source=ObservationSource.MANUAL_IMPORT)
        rig.files({"202612": december_file(FULL)})
        report = rig.run(until=END, mode=WriteMode.APPLY)
        (kept,) = rig.stored(ObservationSource.MANUAL_IMPORT)
        assert kept.value == 42.0
        assert report.filled == 0

    def test_a_flagged_manual_import_row_is_not_written_again(self) -> None:
        rig = Rig()
        rig.seed(GAPPED)
        rig.seed(
            [(HOLE_HOUR, 42.0)],
            source=ObservationSource.MANUAL_IMPORT,
            status=QcStatus.QC_FAILED,
        )
        rig.files({"202612": december_file(FULL)})
        rig.run(until=END, mode=WriteMode.APPLY)
        (kept,) = rig.stored(ObservationSource.MANUAL_IMPORT)
        assert (kept.value, kept.qc_status) == (42.0, QcStatus.QC_FAILED)

    def test_readings_that_failed_qc_do_not_count_as_live(self) -> None:
        rig = Rig()
        rig.seed(FULL)
        # Two of the six readings in (11:00, 12:00] failed QC: 4 usable.
        failed = [
            (utc(2026, 12, 10, 11, 20), 500.0),
            (utc(2026, 12, 10, 11, 30), 500.0),
        ]
        rig.seed(failed, status=QcStatus.QC_FAILED)
        rig.files({"202612": december_file(FULL)})
        assert rig.run(until=END).filled == 1

    def test_hours_before_the_first_live_row_are_never_touched(self) -> None:
        imported = [(utc(2026, 12, 10, 4) + k * HOUR, 9.0) for k in range(4)]
        rig = Rig()
        rig.seed(imported)  # the A6 history: on the hour, before the first live row
        rig.seed(FULL)
        rig.files({"202612": december_file(FULL)})
        report = rig.run(until=END, mode=WriteMode.APPLY)
        assert report.filled == 0
        assert len(rig.stored()) == len(imported) + len(FULL)

    def test_hole_hours_start_at_the_hour_holding_the_first_live_row(self) -> None:
        rig = Rig()
        rig.seed([(START, 10.0)])  # one live reading in the hour ending 09:00
        rows = rig.stored()
        first = first_live_row(rows)
        assert first == START
        assert first is not None
        holes = hole_hours(rows, first_live=first, until=utc(2026, 12, 10, 11, 30))
        assert holes == [utc(2026, 12, 10, h) for h in (9, 10, 11)]


class TestNoOverwrite:
    def test_no_existing_row_changes(self) -> None:
        rig = Rig()
        rig.seed(GAPPED)
        rig.seed(
            [(utc(2026, 12, 10, 15), 77.0)], source=ObservationSource.MANUAL_IMPORT
        )
        before = {
            (r.id, r.timestamp, r.value, r.source, r.qc_status) for r in rig.stored()
        }
        rig.files({"202612": december_file(FULL)})

        rig.run(until=END, mode=WriteMode.APPLY)

        after = {
            (r.id, r.timestamp, r.value, r.source, r.qc_status) for r in rig.stored()
        }
        assert before <= after
        assert len(after - before) == 1

    def test_a_rerun_writes_nothing(self) -> None:
        rig = Rig()
        rig.seed(GAPPED)
        rig.files({"202612": december_file(FULL)})
        rig.run(until=END, mode=WriteMode.APPLY)
        snapshot = {(r.id, r.value, r.qc_status) for r in rig.stored()}

        again = rig.run(until=END, mode=WriteMode.APPLY)

        assert again.filled == 0
        assert {(r.id, r.value, r.qc_status) for r in rig.stored()} == snapshot

    def test_a_changed_file_does_not_rewrite_a_filled_hour(self) -> None:
        rig = Rig()
        rig.seed(GAPPED)
        rig.files({"202612": december_file(FULL)})
        rig.run(until=END, mode=WriteMode.APPLY)
        restated = [(t, v + 5.0) for t, v in FULL]
        rig.files({"202612": december_file(restated)})
        rig.run(until=END, mode=WriteMode.APPLY)
        (filled,) = rig.stored(ObservationSource.MANUAL_IMPORT)
        assert filled.value == pytest.approx(hour_mean(FULL, HOLE_HOUR))


class TestFileFailures:
    def test_a_file_that_fails_to_decompress_writes_nothing(self) -> None:
        rig = Rig()
        rig.seed(GAPPED)
        before = len(rig.stored())
        rig.files({"202612": december_file(FULL)[:-8]})  # truncated: bad gzip checksum
        with pytest.raises(GapFillError, match="2026-12"):
            rig.run(until=END, mode=WriteMode.APPLY)
        assert len(rig.stored()) == before

    def test_a_file_that_fails_to_parse_writes_nothing(self) -> None:
        rig = Rig()
        rig.seed(GAPPED)
        before = len(rig.stored())
        rig.files({"202612": gzip.compress(b"not,a,bafu,file\n1,2,3,4\n")})
        with pytest.raises(GapFillError):
            rig.run(until=END, mode=WriteMode.APPLY)
        assert len(rig.stored()) == before

    def test_the_run_records_the_sha256_of_each_file_read(self) -> None:
        import hashlib

        rig = Rig()
        rig.seed(GAPPED)
        content = december_file(FULL)
        rig.files({"202612": content})
        report = rig.run(until=END)
        assert report.file_sha256 == {"2026-12": hashlib.sha256(content).hexdigest()}


class TestRefusals:
    @pytest.mark.parametrize("gauge", [2251, 2252, 2206, 2414])
    def test_litre_labelled_gauges_are_refused_and_nothing_is_fetched(
        self, gauge: int
    ) -> None:
        rig = Rig(gauge=gauge)
        rig.seed(GAPPED)
        rig.files({"202612": december_file(FULL, gauge=gauge)})
        before = len(rig.stored())

        report = rig.run(until=END, mode=WriteMode.APPLY)

        (outcome,) = report.gauges
        assert outcome.status is GaugeStatus.REFUSED_LITRE_LABELLED
        assert len(rig.stored()) == before
        assert rig.fetcher.calls == []

    def test_a_code_that_is_not_a_bafu_gauge_number_is_skipped(self) -> None:
        rig = Rig(code="CH-ABC")
        rig.seed(GAPPED)
        (outcome,) = rig.run(until=END).gauges
        assert outcome.status is GaugeStatus.NOT_A_BAFU_GAUGE

    def test_a_gauge_without_live_rows_is_left_alone(self) -> None:
        rig = Rig()
        rig.seed([(utc(2026, 12, 10, 4), 9.0)])  # on-the-hour history only
        (outcome,) = rig.run(until=END).gauges
        assert outcome.status is GaugeStatus.NO_LIVE_ROWS

    def test_a_station_of_another_tenant_is_refused(self) -> None:
        rig = Rig()
        rig.seed(GAPPED)
        rig.principal = WritePrincipal(id=None, tenant_id=TenantId(UUID(int=99)))
        with pytest.raises(TenantIsolationError):
            rig.run(until=END, mode=WriteMode.APPLY)
        assert rig.stored(ObservationSource.MANUAL_IMPORT) == []


class TestDryRun:
    def test_default_mode_writes_nothing_and_reports_what_it_would(self) -> None:
        rig = Rig()
        rig.seed(GAPPED)
        rig.files({"202612": december_file(FULL)})
        before = len(rig.stored())

        report = rig.run(until=END)

        assert report.outcome is RunOutcome.DRY_RUN
        assert report.filled == 1
        assert len(rig.stored()) == before

    def test_the_flow_default_is_the_dry_run(self) -> None:
        import inspect

        from sapphire_flow.flows.fill_bafu_hourly_gaps import (
            fill_bafu_hourly_gaps_flow,
        )

        params = inspect.signature(fill_bafu_hourly_gaps_flow.fn).parameters
        assert params["mode"].default is WriteMode.DRY_RUN
        assert params["allow_flagged_above_threshold"].default is FlaggedGate.ENFORCE


class TestSummary:
    def test_counts_hours_filled_and_still_missing(self) -> None:
        # Two holes (12:00 and 14:00); the file only has the first.
        drop = {utc(2026, 12, 10, 13, m) for m in (20, 30, 40)}
        series = live_series(START, END, drop=drop)
        file_only_12 = month_file(
            file_row(2016, utc(2026, 12, 10, 11), hour_mean(FULL, HOLE_HOUR)),
        )
        rig = Rig()
        rig.seed(
            [
                (t, v)
                for (t, v) in series
                if t not in {utc(2026, 12, 10, 11, 20), utc(2026, 12, 10, 11, 30)}
            ]
        )
        rig.files({"202612": file_only_12})

        (gauge,) = rig.run(until=END).gauges

        assert (gauge.holes, gauge.filled, gauge.still_missing) == (2, 1, 1)


class TestFlaggedGate:
    def jump_file(self) -> bytes:
        # The filled hour is a flood-sized jump no neighbour supports.
        return month_file(file_row(2016, utc(2026, 12, 10, 11), 5000.0))

    def test_dry_run_counts_the_hours_qc_would_flag(self) -> None:
        rig = Rig()
        rig.seed(GAPPED)
        rig.files({"202612": self.jump_file()})
        report = rig.run(until=END)
        assert report.flagged == 1
        assert report.above_flagged_threshold

    def test_apply_refuses_above_the_threshold_and_writes_nothing(self) -> None:
        rig = Rig()
        rig.seed(GAPPED)
        rig.files({"202612": self.jump_file()})
        before = len(rig.stored())

        report = rig.run(until=END, mode=WriteMode.APPLY)

        assert report.outcome is RunOutcome.REFUSED_FLAGGED_ABOVE_THRESHOLD
        assert len(rig.stored()) == before

    def test_apply_writes_when_explicitly_allowed(self) -> None:
        rig = Rig()
        rig.seed(GAPPED)
        rig.files({"202612": self.jump_file()})

        report = rig.run(
            until=END,
            mode=WriteMode.APPLY,
            gate=FlaggedGate.ALLOW_ABOVE_THRESHOLD,
        )

        assert report.outcome is RunOutcome.APPLIED
        (row,) = rig.stored(ObservationSource.MANUAL_IMPORT)
        assert row.qc_status in {QcStatus.QC_FAILED, QcStatus.QC_SUSPECT}

    def test_clean_fill_gets_a_qc_verdict_that_model_input_accepts(self) -> None:
        rig = Rig()
        rig.seed(GAPPED)
        rig.files({"202612": december_file(FULL)})
        rig.run(until=END, mode=WriteMode.APPLY)
        (row,) = rig.stored(ObservationSource.MANUAL_IMPORT)
        assert row.qc_status in {QcStatus.QC_PASSED, QcStatus.QC_UNCHECKED}


class TestInsertOnlyGuard:
    def test_a_store_that_updates_an_existing_row_fails_the_run_and_rolls_back(
        self,
    ) -> None:
        rig = Rig(store=FakeUpdatingStore())
        rig.seed(GAPPED)
        rig.files({"202612": december_file(FULL)})
        before = len(rig.stored())

        with pytest.raises(GapFillError, match=r"2016.*UPDATED 1.*2026-12-10T12:00"):
            rig.run(until=END, mode=WriteMode.APPLY)

        assert len(rig.stored()) == before
        assert rig.stored(ObservationSource.MANUAL_IMPORT) == []


class TestQcMustSettle:
    def test_verdicts_still_stale_after_the_retries_roll_the_gauge_back(self) -> None:
        rig = Rig(store=FakeStaleStore())
        rig.seed(GAPPED)
        rig.files({"202612": december_file(FULL)})
        before = len(rig.stored())

        with pytest.raises(QcNotSettledError, match="stale after 3 attempts"):
            rig.run(until=END, mode=WriteMode.APPLY)

        assert len(rig.stored()) == before

    def test_rows_no_rule_applies_to_refuse_the_apply_by_default(self) -> None:
        rig = Rig(qc_rules=NO_RULES)
        rig.seed(GAPPED)
        rig.files({"202612": december_file(FULL)})

        dry = rig.run(until=END)
        report = rig.run(until=END, mode=WriteMode.APPLY)

        assert dry.gauges[0].unchecked == 1
        assert report.outcome is RunOutcome.REFUSED_UNCHECKED
        assert rig.stored(ObservationSource.MANUAL_IMPORT) == []

    def test_an_explicit_policy_allows_unchecked_rows(self) -> None:
        rig = Rig(qc_rules=NO_RULES)
        rig.seed(GAPPED)
        rig.files({"202612": december_file(FULL)})

        report = rig.run(
            until=END, mode=WriteMode.APPLY, unchecked=UncheckedPolicy.ALLOW
        )

        assert report.outcome is RunOutcome.APPLIED
        assert report.gauges[0].unchecked == 1
        (row,) = rig.stored(ObservationSource.MANUAL_IMPORT)
        assert row.qc_status is QcStatus.QC_UNCHECKED


class TestFlaggedThresholdBoundary:
    @staticmethod
    def share(flagged: int, filled: int) -> GapFillReport:
        return GapFillReport(
            mode=WriteMode.DRY_RUN,
            outcome=RunOutcome.DRY_RUN,
            until=ensure_utc(END),
            group_name="g",
            gauges=(
                GaugeReport(
                    code="2016",
                    status=GaugeStatus.PROCESSED,
                    filled=filled,
                    flagged=flagged,
                ),
            ),
        )

    @pytest.mark.parametrize(("flagged", "filled"), [(0, 1000), (5, 1000), (1, 200)])
    def test_at_or_below_half_a_percent_passes(self, flagged: int, filled: int) -> None:
        assert not self.share(flagged, filled).above_flagged_threshold

    @pytest.mark.parametrize(("flagged", "filled"), [(6, 1000), (2, 200), (1, 1)])
    def test_more_than_half_a_percent_is_above(self, flagged: int, filled: int) -> None:
        assert self.share(flagged, filled).above_flagged_threshold

    def test_nothing_filled_is_never_above(self) -> None:
        assert not self.share(0, 0).above_flagged_threshold


class TestHoleRuleMatchesA4b:
    def obs(self, minute: int, value: float, source=ObservationSource.MEASURED):  # noqa: ANN001, ANN202
        from dataclasses import replace

        from tests.conftest import make_observation

        base = make_observation(
            station_id=StationId(UUID(int=1)),
            timestamp=ensure_utc(utc(2026, 12, 10, 11, minute)),
            value=value,
        )
        return replace(base, source=source)

    def holes(self, rows):  # noqa: ANN001, ANN202
        first = ensure_utc(utc(2026, 12, 10, 8, 10))
        return hole_hours(
            [*rows], first_live=first, until=ensure_utc(utc(2026, 12, 10, 12))
        )

    def test_a_nan_reading_is_not_a_live_reading(self) -> None:
        rows = [self.obs(m, 1.0) for m in (10, 20, 30, 40)] + [self.obs(50, math.nan)]
        assert utc(2026, 12, 10, 12) in self.holes(rows)

    def test_two_sources_at_one_stamp_count_once(self) -> None:
        rows = [self.obs(m, 1.0) for m in (10, 20, 30, 40)]
        rows.append(self.obs(10, 1.0, ObservationSource.RATING_CURVE_DERIVED))
        assert utc(2026, 12, 10, 12) in self.holes(rows)

    def test_five_distinct_finite_readings_make_the_hour_present(self) -> None:
        rows = [self.obs(m, 1.0) for m in (10, 20, 30, 40, 50)]
        assert utc(2026, 12, 10, 12) not in self.holes(rows)


class UnboundedReadError(AssertionError):
    pass


class BoundedStore(FakeObservationStore):
    """Raises on any read the gap fill must not issue: the whole-history summary, a
    read from before `since` (less the QC lead-in) or past `until`, or a read that
    names no time range."""

    def __init__(self, since: datetime, until: datetime) -> None:
        super().__init__()
        self.since, self.until = since, until
        self.reads: list[tuple[datetime, datetime]] = []

    def fetch_station_summary(self, station_id):  # type: ignore[no-untyped-def]  # noqa: ANN001, ANN201
        raise UnboundedReadError("fetch_station_summary reads the whole history")

    def fetch_observations(self, station_id, parameter, start, end, **kw):  # type: ignore[no-untyped-def]  # noqa: ANN001, ANN003, ANN201
        if start < self.since - timedelta(hours=2) or end > self.until + timedelta(
            seconds=1
        ):
            raise UnboundedReadError(
                f"read ({start}, {end}) is outside the run's range"
            )
        self.reads.append((start, end))
        return super().fetch_observations(station_id, parameter, start, end, **kw)


class TestReadsAreBounded:
    SINCE = utc(2026, 8, 1)

    def rig(self) -> tuple[Rig, BoundedStore]:
        store = BoundedStore(self.SINCE, END)
        rig = Rig(store=store)
        # About 100 days of A6-style hourly rows, then the live record.
        rig.seed([(self.SINCE + k * HOUR, 9.0) for k in range(24 * 100)])
        rig.seed(GAPPED)
        rig.files({"202612": december_file(FULL)})
        return rig, store

    @pytest.mark.parametrize("mode", [WriteMode.DRY_RUN, WriteMode.APPLY])
    def test_no_unbounded_read_is_issued(self, mode: WriteMode) -> None:
        rig, store = self.rig()
        store.reads.clear()

        report = rig.run(until=END, mode=mode, since=self.SINCE)

        assert report.filled == 1
        assert max(end - start for start, end in store.reads) <= timedelta(days=90)

    def test_the_search_for_the_first_live_row_starts_at_since(self) -> None:
        rig, store = self.rig()
        store.reads.clear()

        rig.run(until=END, since=self.SINCE)

        assert min(start for start, _ in store.reads) == self.SINCE

    def test_a_since_inside_the_live_record_starts_the_search_there(self) -> None:
        rig, _ = self.rig()

        report = rig.run(until=END, since=utc(2026, 12, 10, 9))

        (gauge,) = report.gauges
        assert gauge.first_live == utc(2026, 12, 10, 9, 10)
        assert report.filled == 1  # the hole at 12:00 is after `since`

    def test_hours_before_since_are_never_filled(self) -> None:
        rig, _ = self.rig()

        report = rig.run(until=END, since=utc(2026, 12, 10, 13))

        assert report.filled == 0  # the only hole, 12:00, is before `since`
        (gauge,) = report.gauges
        assert gauge.first_live == utc(2026, 12, 10, 13, 10)

    @pytest.mark.parametrize("since", [END, END + timedelta(hours=1)])
    def test_since_not_before_until_fails_before_anything_is_read(
        self, since: datetime
    ) -> None:
        rig, store = self.rig()
        store.reads.clear()

        with pytest.raises(ConfigurationError, match="since"):
            rig.run(until=END, since=since)

        assert store.reads == []
        assert rig.fetcher.calls == []


class TestFirstLiveRow:
    def test_it_is_reported_per_gauge(self) -> None:
        rig = Rig()
        rig.seed(GAPPED)
        rig.files({"202612": december_file(FULL)})

        (gauge,) = rig.run(until=END).gauges

        assert gauge.first_live == START
        assert gauge.to_json()["first_live"] == START.isoformat()

    def test_a_first_live_row_within_a_scan_window_of_since_is_warned_about(
        self,
    ) -> None:
        rig = Rig()
        rig.seed(GAPPED)
        rig.files({"202612": december_file(FULL)})

        with capture_logs() as logs:
            rig.run(until=END, since=START - timedelta(days=10))

        (warning,) = [
            e for e in logs if e["event"] == "bafu_gap_fill.first_live_near_since"
        ]
        assert (warning["gauge"], warning["log_level"]) == ("2016", "warning")

    def test_a_first_live_row_far_after_since_is_not_warned_about(self) -> None:
        rig = Rig()
        rig.seed(GAPPED)
        rig.files({"202612": december_file(FULL)})

        with capture_logs() as logs:
            rig.run(until=END, since=START - timedelta(days=200))

        assert not [
            e for e in logs if e["event"] == "bafu_gap_fill.first_live_near_since"
        ]


class TestFlaggedByRule:
    def test_the_rule_that_fired_is_reported_per_gauge(self) -> None:
        rig = Rig()
        rig.seed(GAPPED)
        rig.files({"202612": month_file(file_row(2016, utc(2026, 12, 10, 11), 5000.0))})

        (gauge,) = rig.run(until=END).gauges

        assert gauge.flagged == 1
        assert gauge.flagged_by_rule == {"rate_of_change": 1}
        assert gauge.to_json()["flagged_by_rule"] == {"rate_of_change": 1}

    def test_an_unflagged_gauge_reports_no_rules(self) -> None:
        rig = Rig()
        rig.seed(GAPPED)
        rig.files({"202612": december_file(FULL)})
        (gauge,) = rig.run(until=END).gauges
        assert gauge.flagged_by_rule == {}


class TestFilledRowsAreJudgedAtTheHourlyCadence:
    def rig(self) -> Rig:
        # A hole at 12:00 with no live reading at 12:00 itself (so the filled row sits
        # between 11:50 and 12:10), and a later hole at 15:00 that extends the QC window
        # past it so the 12:00 row has a next neighbour.
        rig = Rig()
        rig.seed(
            live_series(
                START,
                END,
                drop={
                    utc(2026, 12, 10, 11, 20),
                    utc(2026, 12, 10, 11, 30),
                    utc(2026, 12, 10, 12),
                    utc(2026, 12, 10, 14, 20),
                    utc(2026, 12, 10, 14, 30),
                },
            )
        )
        # About 40 % above its 10 minute neighbours: the 10 minute spike tolerance
        # (0.10) flags it, the hourly one (0.75) does not.
        rig.files(
            {
                "202612": month_file(
                    file_row(2016, utc(2026, 12, 10, 11), 14.5),
                    file_row(
                        2016,
                        utc(2026, 12, 10, 14),
                        hour_mean(FULL, utc(2026, 12, 10, 15)),
                    ),
                )
            }
        )
        return rig

    def test_an_hourly_value_the_ten_minute_rules_would_flag_passes(self) -> None:
        rig = self.rig()

        report = rig.run(until=END, mode=WriteMode.APPLY)

        filled = rig.stored(ObservationSource.MANUAL_IMPORT)
        assert report.flagged == 0
        assert {f.qc_status for f in filled} == {QcStatus.QC_PASSED}
        assert [f.qc_flags for f in filled] == [[], []]

    def test_a_dry_run_judges_at_the_hourly_cadence_too(self) -> None:
        assert self.rig().run(until=END).flagged == 0


class TestGaugeCodes:
    def two_gauges(self) -> Rig:
        rig = Rig()
        other = make_station_config(station_id=StationId(uuid4()), code="2017")
        rig.stations.store_station(other)
        rig.group = replace(rig.group, station_ids=rig.group.station_ids | {other.id})
        rig.seed(GAPPED)
        rig.files({"202612": december_file(FULL)})
        return rig

    def test_the_whole_group_is_processed_by_default(self) -> None:
        report = self.two_gauges().run(until=END)
        assert [g.code for g in report.gauges] == ["2016", "2017"]

    def test_only_the_named_gauges_are_processed(self) -> None:
        report = self.two_gauges().run(until=END, gauge_codes=frozenset({"2016"}))
        assert [g.code for g in report.gauges] == ["2016"]

    def test_a_code_outside_the_group_fails_before_anything_is_read(self) -> None:
        spy = SpyStore()
        rig = Rig(store=spy)
        rig.seed(GAPPED)
        rig.files({"202612": december_file(FULL)})
        spy.reads.clear()

        with pytest.raises(ConfigurationError, match="9999"):
            rig.run(until=END, gauge_codes=frozenset({"2016", "9999"}))

        assert spy.reads == []
        assert rig.fetcher.calls == []

    def test_an_empty_selection_is_an_error_not_the_whole_group(self) -> None:
        with pytest.raises(ConfigurationError, match="empty"):
            self.two_gauges().run(until=END, gauge_codes=frozenset())


class TestHourlyStepAndRuleCoverage:
    """A rule set with no 3600 s rules leaves the filled rows `unchecked`, not
    `unjudged`: the zero-rule count must see the forced step too."""

    @staticmethod
    def only_ten_minute_rules() -> QcRuleSet:
        every = resolve_qc_rules()[0]
        return QcRuleSet(
            version=every.version,
            rules=tuple(r for r in every.rules if r.time_step == TEN_MIN),
        )

    def rig(self) -> Rig:
        rig = Rig(qc_rules=self.only_ten_minute_rules())
        rig.seed(GAPPED)
        rig.files({"202612": december_file(FULL)})
        return rig

    def test_filled_rows_with_no_hourly_rule_are_unchecked_not_unjudged(self) -> None:
        (gauge,) = self.rig().run(until=END).gauges
        assert (gauge.unchecked, gauge.unjudged) == (1, 0)

    def test_apply_refuses_them_under_the_default_policy(self) -> None:
        rig = self.rig()

        report = rig.run(until=END, mode=WriteMode.APPLY)

        assert report.outcome is RunOutcome.REFUSED_UNCHECKED
        assert rig.stored(ObservationSource.MANUAL_IMPORT) == []
