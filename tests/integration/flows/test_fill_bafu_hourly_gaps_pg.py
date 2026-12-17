"""The gap fill's per-gauge transaction against a real PostGIS database.

Fakes are more permissive than the database: this checks that the real write scope
commits a gauge's rows with their QC verdicts, rolls both back together when anything
raises after the write, and that the store's UPDATE-on-conflict is caught, not allowed
to overwrite an existing row.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from itertools import count
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

import pytest

from sapphire_flow.config.qc_rules import resolve_qc_rules
from sapphire_flow.flows.fill_bafu_hourly_gaps import (
    _transaction,  # pyright: ignore[reportPrivateUsage]
)
from sapphire_flow.services.bafu_hourly_gap_fill import (
    GapFillDeps,
    GapFillError,
    GapFillReport,
    RunOutcome,
    WriteMode,
    fill_hourly_gaps,
)
from sapphire_flow.store.clim_baseline_store import PgClimBaselineStore
from sapphire_flow.store.observation_store import PgObservationStore
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.store.tenant_store import PgTenantStore
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import ObservationSource, QcStatus
from sapphire_flow.types.ids import StationGroupId, StationId
from sapphire_flow.types.observation import RawObservation
from sapphire_flow.types.station import StationGroup
from tests.conftest import make_station_config
from tests.integration.committed_database import (
    isolated_committed_db_engine as isolated_committed_db_engine,
)
from tests.unit.services.test_bafu_hourly_gap_fill import (
    END,
    FULL,
    GAPPED,
    HOLE_HOUR,
    HOUR,
    FakeFetcher,
    file_row,
    hour_mean,
    month_file,
    utc,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    import sqlalchemy as sa

    from sapphire_flow.services.bafu_hourly_gap_fill import WritableObservationStore
    from sapphire_flow.types.observation import Observation

WINDOW = (ensure_utc(utc(2000, 1, 1)), ensure_utc(utc(2100, 1, 1)))
_GAUGES = count(7100)


@dataclass
class Gauge:
    code: str
    station_id: UUID

    @property
    def number(self) -> int:
        return int(self.code)


@dataclass
class Setup:
    engine: sa.Engine
    gauges: list[Gauge]
    group: StationGroup

    def rows(
        self, gauge: Gauge, source: ObservationSource | None = None
    ) -> list[Observation]:
        with self.engine.connect() as conn:
            found = PgObservationStore(conn).fetch_observations(
                gauge.station_id,  # pyright: ignore[reportArgumentType]
                "discharge",
                *WINDOW,
            )
        return [r for r in found if source is None or r.source is source]

    def run(
        self,
        write_scope: Callable[[], object] | None = None,
    ) -> GapFillReport:
        from sapphire_flow.services.bafu_hourly_gap_fill import (
            FlaggedGate,
            UncheckedPolicy,
        )

        with self.engine.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        ) as conn:
            deps = GapFillDeps(
                stations=PgStationStore(conn),
                observations=PgObservationStore(conn),
                baselines=PgClimBaselineStore(conn),
                tenants=PgTenantStore(conn),
                audit=None,
                qc_rules=resolve_qc_rules()[0],
                fetcher=FakeFetcher({"202612": december_file(self.gauges)}),
                clock=lambda: ensure_utc(END),
                sleep=lambda _s: None,
                new_id=uuid4,
                write_scope=write_scope  # pyright: ignore[reportArgumentType]
                or (lambda: _transaction(self.engine)),
            )
            return fill_hourly_gaps(
                self.group,
                deps,
                until=ensure_utc(END),
                mode=WriteMode.APPLY,
                gate=FlaggedGate.ENFORCE,
                unchecked=UncheckedPolicy.REFUSE,
                excluded_gauges=frozenset(),
            )


def seed_gauge(engine: sa.Engine, number: int) -> Gauge:
    station = make_station_config(station_id=StationId(uuid4()), code=str(number))
    raws = [
        RawObservation(
            station_id=station.id,
            timestamp=ensure_utc(t),
            parameter="discharge",
            value=v,
            source=ObservationSource.MEASURED,
        )
        for t, v in GAPPED
    ]
    with engine.begin() as conn:
        PgStationStore(conn).store_station(station)
        store = PgObservationStore(conn)
        for identity in store.store_raw_observations(raws):
            store.update_qc(identity, QcStatus.QC_PASSED, [])
    return Gauge(code=station.code, station_id=station.id)


def make_setup(engine: sa.Engine, gauge_count: int) -> Setup:
    gauges = [seed_gauge(engine, next(_GAUGES)) for _ in range(gauge_count)]
    with engine.connect() as conn:
        stations = [
            PgStationStore(conn).fetch_station(g.station_id)  # pyright: ignore[reportArgumentType]
            for g in gauges
        ]
    assert all(s is not None for s in stations)
    group = StationGroup(
        id=StationGroupId(uuid4()),
        name="bafu-subdaily-shadow",
        station_ids=frozenset(g.station_id for g in gauges),  # pyright: ignore[reportArgumentType]
        created_at=ensure_utc(utc(2026, 1, 1)),
        tenant_id=stations[0].tenant_id,  # pyright: ignore[reportOptionalMemberAccess]
    )
    return Setup(engine=engine, gauges=gauges, group=group)


@pytest.fixture
def setup(isolated_committed_db_engine: sa.Engine) -> Setup:
    return make_setup(isolated_committed_db_engine, 1)


def december_file(gauges: list[Gauge]) -> bytes:
    """START-stamped hourly means for the hours ending 09:00 .. 20:00, every gauge."""
    stamps = [utc(2026, 12, 10, 8) + k * HOUR for k in range(12)]
    return month_file(
        *(
            file_row(g.number, s, hour_mean(FULL, s + HOUR))
            for g in gauges
            for s in stamps
        )
    )


class TestRealWriteScope:
    def test_an_exception_after_write_and_qc_rolls_back_rows_and_verdicts(
        self, setup: Setup
    ) -> None:
        (gauge,) = setup.gauges
        seeded = setup.rows(gauge)
        inside: list[tuple[ObservationSource, QcStatus]] = []

        @contextmanager
        def explode_after_the_body() -> Iterator[WritableObservationStore]:
            with _transaction(setup.engine) as store:
                yield store
                # The write and its QC verdicts exist here, inside the transaction.
                inside.extend(
                    (r.source, r.qc_status)
                    for r in store.fetch_observations(
                        gauge.station_id,  # pyright: ignore[reportArgumentType]
                        "discharge",
                        *WINDOW,
                    )
                    if r.source is ObservationSource.MANUAL_IMPORT
                )
                raise RuntimeError("forced after the write")

        with pytest.raises(RuntimeError, match="forced"):
            setup.run(explode_after_the_body)

        assert [qc for _, qc in inside] != [QcStatus.RAW] and len(inside) == 1
        after = setup.rows(gauge)
        assert setup.rows(gauge, ObservationSource.MANUAL_IMPORT) == []
        assert [(r.id, r.value, r.qc_status) for r in after] == [
            (r.id, r.value, r.qc_status) for r in seeded
        ]

    def test_a_successful_run_commits_rows_with_verdicts_and_a_rerun_writes_nothing(
        self, setup: Setup
    ) -> None:
        (gauge,) = setup.gauges

        first = setup.run()
        (filled,) = setup.rows(gauge, ObservationSource.MANUAL_IMPORT)
        second = setup.run()

        assert first.outcome is RunOutcome.APPLIED
        assert (filled.timestamp, filled.qc_status) == (
            ensure_utc(HOLE_HOUR),
            QcStatus.QC_PASSED,
        )
        assert second.filled == 0
        assert setup.rows(gauge, ObservationSource.MANUAL_IMPORT) == [filled]

    def test_an_existing_differing_row_trips_the_update_guard_and_is_untouched(
        self, setup: Setup
    ) -> None:
        (gauge,) = setup.gauges

        @contextmanager
        def other_run_wrote_first() -> Iterator[WritableObservationStore]:
            # A concurrent fill commits a differing row for the hour after this run
            # read the record and before it writes: the store's upsert would update it.
            with setup.engine.begin() as conn:
                PgObservationStore(conn).store_raw_observations(
                    [
                        RawObservation(
                            station_id=gauge.station_id,  # pyright: ignore[reportArgumentType]
                            timestamp=ensure_utc(HOLE_HOUR),
                            parameter="discharge",
                            value=123.0,
                            source=ObservationSource.MANUAL_IMPORT,
                        )
                    ]
                )
            with _transaction(setup.engine) as store:
                yield store

        with pytest.raises(GapFillError, match=gauge.code) as raised:
            setup.run(other_run_wrote_first)

        assert "UPDATED" in str(raised.value)
        (existing,) = setup.rows(gauge, ObservationSource.MANUAL_IMPORT)
        assert (existing.value, existing.qc_status) == (123.0, QcStatus.RAW)

    def test_a_later_gauge_failing_names_the_gauges_already_committed(
        self, isolated_committed_db_engine: sa.Engine
    ) -> None:
        two = make_setup(isolated_committed_db_engine, 2)
        calls = count(1)

        @contextmanager
        def second_gauge_fails() -> Iterator[WritableObservationStore]:
            with _transaction(two.engine) as store:
                yield store
                if next(calls) == 2:
                    raise GapFillError("forced on the second gauge")

        with pytest.raises(GapFillError) as raised:
            two.run(second_gauge_fails)

        filled = [
            g.code for g in two.gauges if two.rows(g, ObservationSource.MANUAL_IMPORT)
        ]
        assert len(filled) == 1
        assert raised.value.committed == tuple(filled)
