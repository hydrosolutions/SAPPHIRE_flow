from __future__ import annotations

import random
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

if TYPE_CHECKING:
    from sapphire_flow.types.ids import StationId

from uuid import uuid4

from sapphire_flow.store.observation_store import PgObservationStore
from sapphire_flow.store.rating_curve_store import PgRatingCurveStore
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.domain import QcFlag
from sapphire_flow.types.enums import (
    InterpolationMethod,
    ObservationSource,
    QcStatus,
)
from sapphire_flow.types.ids import RatingCurveId
from sapphire_flow.types.observation import RawObservation
from sapphire_flow.types.rating_curve import RatingCurve
from tests.conftest import make_observation, make_station_config


def _seed_station(
    conn: sa.Connection, rng_seed: int = 1, code: str = "TEST-001"
) -> StationId:
    station = make_station_config(code=code, rng=random.Random(rng_seed))
    PgStationStore(conn).store_station(station)
    return station.id


def _utc(year: int = 2025, month: int = 1, day: int = 1, hour: int = 0):
    return ensure_utc(datetime(year, month, day, hour, tzinfo=UTC))


def _raw(station_id: StationId, hour: int, value: float = 10.0) -> RawObservation:
    return RawObservation(
        station_id=station_id,
        timestamp=_utc(hour=hour),
        parameter="discharge",
        value=value,
        source=ObservationSource.MEASURED,
    )


class TestStoreRawAndFetch:
    def test_store_raw_and_fetch(self, db_connection: sa.Connection) -> None:
        sid = _seed_station(db_connection)
        store = PgObservationStore(db_connection)

        raws = [_raw(sid, hour=0), _raw(sid, hour=1)]
        ids = store.store_raw_observations(raws)

        assert len(ids) == 2

        fetched = store.fetch_observations(
            station_id=sid,
            parameter="discharge",
            start=_utc(hour=0),
            end=_utc(hour=2),
        )
        assert len(fetched) == 2
        assert all(o.qc_status == QcStatus.RAW for o in fetched)
        assert all(o.qc_flags == [] for o in fetched)
        assert all(o.station_id == sid for o in fetched)


class TestUpdateQc:
    def test_update_qc(self, db_connection: sa.Connection) -> None:
        sid = _seed_station(db_connection, rng_seed=2)
        store = PgObservationStore(db_connection)

        [oid] = store.store_raw_observations([_raw(sid, hour=0)])

        flag = QcFlag(
            rule_id="range_check",
            rule_version="1.0",
            status=QcStatus.QC_SUSPECT,
            detail="value near upper bound",
        )
        store.update_qc(oid, QcStatus.QC_SUSPECT, [flag], qc_rule_version="1.0")

        fetched = store.fetch_observations(
            station_id=sid,
            parameter="discharge",
            start=_utc(hour=0),
            end=_utc(hour=1),
        )
        assert len(fetched) == 1
        obs = fetched[0]
        assert obs.qc_status == QcStatus.QC_SUSPECT
        assert len(obs.qc_flags) == 1
        assert obs.qc_flags[0].rule_id == "range_check"
        assert obs.qc_flags[0].status == QcStatus.QC_SUSPECT
        assert obs.qc_rule_version == "1.0"


class TestFetchHalfOpenRange:
    def test_fetch_half_open_range(self, db_connection: sa.Connection) -> None:
        sid = _seed_station(db_connection, rng_seed=3)
        store = PgObservationStore(db_connection)

        store.store_raw_observations(
            [
                _raw(sid, hour=0),
                _raw(sid, hour=6),
                _raw(sid, hour=12),
                _raw(sid, hour=23),
            ]
        )

        start = _utc(hour=6)
        end = _utc(hour=12)
        fetched = store.fetch_observations(
            station_id=sid, parameter="discharge", start=start, end=end
        )

        timestamps = {o.timestamp for o in fetched}
        assert _utc(hour=6) in timestamps
        assert _utc(hour=12) not in timestamps
        assert _utc(hour=0) not in timestamps
        assert _utc(hour=23) not in timestamps


class TestFetchWithFilters:
    def test_filter_by_qc_status(self, db_connection: sa.Connection) -> None:
        sid = _seed_station(db_connection, rng_seed=4)
        store = PgObservationStore(db_connection)

        [oid0, _oid1] = store.store_raw_observations(
            [_raw(sid, hour=0), _raw(sid, hour=1)]
        )
        store.update_qc(oid0, QcStatus.QC_PASSED, [])

        passed = store.fetch_observations(
            station_id=sid,
            parameter="discharge",
            start=_utc(hour=0),
            end=_utc(hour=2),
            qc_status=QcStatus.QC_PASSED,
        )
        assert len(passed) == 1
        assert passed[0].id == oid0

    def test_filter_by_source(self, db_connection: sa.Connection) -> None:
        sid = _seed_station(db_connection, rng_seed=5)
        store = PgObservationStore(db_connection)

        # store one obs via store_raw_observations (source=MEASURED)
        store.store_raw_observations([_raw(sid, hour=0)])

        # store another with source=MANUAL_IMPORT via store_observations
        obs_manual = make_observation(
            station_id=sid,
            timestamp=_utc(hour=1),
            qc_status=QcStatus.QC_PASSED,
            rng=random.Random(5),
        )
        from dataclasses import replace

        obs_manual = replace(obs_manual, source=ObservationSource.MANUAL_IMPORT)
        store.store_observations([obs_manual])

        measured = store.fetch_observations(
            station_id=sid,
            parameter="discharge",
            start=_utc(hour=0),
            end=_utc(hour=2),
            source=ObservationSource.MEASURED,
        )
        assert len(measured) == 1
        assert measured[0].source == ObservationSource.MEASURED


class TestFetchBatch:
    def test_fetch_batch(self, db_connection: sa.Connection) -> None:
        sid1 = _seed_station(db_connection, rng_seed=6, code="BATCH-001")
        sid2 = _seed_station(db_connection, rng_seed=7, code="BATCH-002")
        store = PgObservationStore(db_connection)

        store.store_raw_observations([_raw(sid1, hour=0), _raw(sid1, hour=1)])
        store.store_raw_observations([_raw(sid2, hour=0)])

        result = store.fetch_observations_batch(
            station_ids=[sid1, sid2],
            parameter="discharge",
            start=_utc(hour=0),
            end=_utc(hour=2),
        )

        assert set(result.keys()) == {sid1, sid2}
        assert len(result[sid1]) == 2
        assert len(result[sid2]) == 1
        assert all(o.station_id == sid1 for o in result[sid1])
        assert all(o.station_id == sid2 for o in result[sid2])

    def test_fetch_batch_empty_station_ids(self, db_connection: sa.Connection) -> None:
        store = PgObservationStore(db_connection)
        result = store.fetch_observations_batch(
            station_ids=[], parameter="discharge", start=_utc(hour=0), end=_utc(hour=1)
        )
        assert result == {}


class TestFetchLatestTimestamp:
    def test_fetch_latest_timestamp(self, db_connection: sa.Connection) -> None:
        sid = _seed_station(db_connection, rng_seed=8)
        store = PgObservationStore(db_connection)

        store.store_raw_observations(
            [_raw(sid, hour=0), _raw(sid, hour=6), _raw(sid, hour=12)]
        )

        latest = store.fetch_latest_timestamp(sid, "discharge")
        assert latest is not None
        assert latest == _utc(hour=12)

    def test_fetch_latest_timestamp_none_when_empty(
        self, db_connection: sa.Connection
    ) -> None:
        sid = _seed_station(db_connection, rng_seed=9)
        store = PgObservationStore(db_connection)

        result = store.fetch_latest_timestamp(sid, "discharge")
        assert result is None


class TestStoreObservationsUpsert:
    def test_upsert_does_not_duplicate(self, db_connection: sa.Connection) -> None:
        sid = _seed_station(db_connection, rng_seed=10)
        store = PgObservationStore(db_connection)

        obs = make_observation(
            station_id=sid,
            timestamp=_utc(hour=0),
            qc_status=QcStatus.QC_PASSED,
            value=42.0,
            rng=random.Random(10),
        )
        store.store_observations([obs])

        # Same natural key, different value
        from dataclasses import replace

        obs_updated = replace(obs, value=99.0)
        store.store_observations([obs_updated])

        fetched = store.fetch_observations(
            station_id=sid,
            parameter="discharge",
            start=_utc(hour=0),
            end=_utc(hour=1),
        )
        assert len(fetched) == 1
        assert fetched[0].value == 99.0

    def test_upsert_updates_qc_fields(self, db_connection: sa.Connection) -> None:
        sid = _seed_station(db_connection, rng_seed=11)
        store = PgObservationStore(db_connection)

        obs = make_observation(
            station_id=sid,
            timestamp=_utc(hour=0),
            qc_status=QcStatus.RAW,
            value=10.0,
            rng=random.Random(11),
        )
        store.store_observations([obs])

        from dataclasses import replace

        obs_qced = replace(obs, qc_status=QcStatus.QC_PASSED, value=10.0)
        store.store_observations([obs_qced])

        fetched = store.fetch_observations(
            station_id=sid,
            parameter="discharge",
            start=_utc(hour=0),
            end=_utc(hour=1),
        )
        assert len(fetched) == 1
        assert fetched[0].qc_status == QcStatus.QC_PASSED


class TestStoreRawDuplicateSkip:
    def test_second_insert_returns_empty_and_no_new_rows(
        self, db_connection: sa.Connection
    ) -> None:
        sid = _seed_station(db_connection, rng_seed=12)
        store = PgObservationStore(db_connection)

        obs = _raw(sid, hour=0)

        first_ids = store.store_raw_observations([obs])
        assert len(first_ids) == 1

        second_ids = store.store_raw_observations([obs])
        assert second_ids == []

        fetched = store.fetch_observations(
            station_id=sid,
            parameter="discharge",
            start=_utc(hour=0),
            end=_utc(hour=1),
        )
        assert len(fetched) == 1


_RC_NOW = ensure_utc(datetime(2025, 1, 1, tzinfo=UTC))


def _seed_rating_curve(
    conn: sa.Connection, station_id: StationId, version: int = 1
) -> RatingCurveId:
    curve_id = RatingCurveId(uuid4())
    PgRatingCurveStore(conn).store_rating_curve(
        RatingCurve(
            id=curve_id,
            station_id=station_id,
            version=version,
            valid_from=_RC_NOW,
            valid_to=None,
            points=[
                {"water_level": 1.0, "discharge": 10.0},
                {"water_level": 2.0, "discharge": 45.0},
            ],
            interpolation=InterpolationMethod.LINEAR,
            uploaded_by=None,
            created_at=_RC_NOW,
        )
    )
    return curve_id


class TestRatingCurveProvenance:
    def test_round_trip_preserves_provenance(
        self, db_connection: sa.Connection
    ) -> None:
        sid = _seed_station(db_connection, rng_seed=41)
        curve_id = _seed_rating_curve(db_connection, sid)
        store = PgObservationStore(db_connection)

        raw = RawObservation(
            station_id=sid,
            timestamp=_utc(hour=0),
            parameter="discharge",
            value=12.3,
            source=ObservationSource.RATING_CURVE_DERIVED,
            rating_curve_id=curve_id,
            rating_curve_correction_version="corr-v1",
        )
        store.store_raw_observations([raw])

        fetched = store.fetch_observations(
            station_id=sid,
            parameter="discharge",
            start=_utc(hour=0),
            end=_utc(hour=1),
        )
        assert len(fetched) == 1
        assert fetched[0].source == ObservationSource.RATING_CURVE_DERIVED
        assert fetched[0].rating_curve_id == curve_id
        assert fetched[0].rating_curve_correction_version == "corr-v1"

    def test_measured_observations_keep_null_provenance(
        self, db_connection: sa.Connection
    ) -> None:
        sid = _seed_station(db_connection, rng_seed=42)
        store = PgObservationStore(db_connection)
        store.store_raw_observations([_raw(sid, hour=0)])

        fetched = store.fetch_observations(
            station_id=sid,
            parameter="discharge",
            start=_utc(hour=0),
            end=_utc(hour=1),
        )
        assert len(fetched) == 1
        assert fetched[0].rating_curve_id is None
        assert fetched[0].rating_curve_correction_version is None

    def test_reupsert_refreshes_provenance_at_unchanged_value(
        self, db_connection: sa.Connection
    ) -> None:
        # BLOCKER regression: a restated curve changes provenance without
        # changing the numeric value. The upsert WHERE gate must fire on a
        # provenance-only change, and the set_ clause must refresh it.
        sid = _seed_station(db_connection, rng_seed=43)
        curve_id = _seed_rating_curve(db_connection, sid)
        store = PgObservationStore(db_connection)

        base = RawObservation(
            station_id=sid,
            timestamp=_utc(hour=0),
            parameter="discharge",
            value=12.3,
            source=ObservationSource.RATING_CURVE_DERIVED,
            rating_curve_id=curve_id,
            rating_curve_correction_version="corr-v1",
        )
        store.store_raw_observations([base])

        from dataclasses import replace

        restated = replace(base, rating_curve_correction_version="corr-v2")
        store.store_raw_observations([restated])

        fetched = store.fetch_observations(
            station_id=sid,
            parameter="discharge",
            start=_utc(hour=0),
            end=_utc(hour=1),
        )
        assert len(fetched) == 1
        assert fetched[0].rating_curve_correction_version == "corr-v2"

    def test_source_check_admits_rating_curve_derived(
        self, db_connection: sa.Connection
    ) -> None:
        # The widened CHECK must accept the new source; against the old
        # two-value CHECK this insert raised IntegrityError.
        sid = _seed_station(db_connection, rng_seed=44)
        curve_id = _seed_rating_curve(db_connection, sid)
        store = PgObservationStore(db_connection)

        raw = RawObservation(
            station_id=sid,
            timestamp=_utc(hour=0),
            parameter="discharge",
            value=99.0,
            source=ObservationSource.RATING_CURVE_DERIVED,
            rating_curve_id=curve_id,
            rating_curve_correction_version=None,
        )
        ids = store.store_raw_observations([raw])
        assert len(ids) == 1

    def test_cross_station_rating_curve_rejected(
        self, db_connection: sa.Connection
    ) -> None:
        # Composite FK (station_id, rating_curve_id) -> rating_curves: an
        # observation may not bind a curve belonging to a DIFFERENT station.
        station_a = _seed_station(db_connection, rng_seed=45, code="RC-A")
        station_b = _seed_station(db_connection, rng_seed=46, code="RC-B")
        curve_b = _seed_rating_curve(db_connection, station_b)
        store = PgObservationStore(db_connection)

        wrong = RawObservation(
            station_id=station_a,
            timestamp=_utc(hour=0),
            parameter="discharge",
            value=5.0,
            source=ObservationSource.RATING_CURVE_DERIVED,
            rating_curve_id=curve_b,
            rating_curve_correction_version=None,
        )
        with pytest.raises(sa.exc.IntegrityError):
            store.store_raw_observations([wrong])


class TestTwoStatusRead:
    """Plan 316 T1 — a caller must be able to ask for `{QC_PASSED,
    QC_UNCHECKED}` in ONE read.

    Plan 272 D5 says forecasts accept both, but `fetch_observations` takes a
    SCALAR status and the store filters by equality, so that policy is not
    expressible today — which is why the consumer half of 272 was never built.
    ⚠️ The existing single-status calls (105 of them across src and tests) must
    keep working verbatim, or this becomes a fleet-wide edit rather than a
    signature change.
    """

    def _seed_one_of_each(self, db_connection: sa.Connection) -> StationId:
        sid = _seed_station(db_connection, rng_seed=31)
        store = PgObservationStore(db_connection)
        store.store_observations(
            [
                make_observation(
                    station_id=sid,
                    timestamp=_utc(hour=h),
                    qc_status=status,
                    value=float(h),
                    rng=random.Random(31 + h),
                )
                for h, status in enumerate(
                    (
                        QcStatus.QC_PASSED,
                        QcStatus.QC_UNCHECKED,
                        QcStatus.QC_FAILED,
                        QcStatus.RAW,
                    )
                )
            ]
        )
        return sid

    def test_a_two_status_read_returns_the_union(
        self, db_connection: sa.Connection
    ) -> None:
        """⛔ The RED assertion. Stated as the DESIRED behaviour: asking for two
        statuses returns both and nothing else. It fails today because the
        parameter is a scalar."""
        sid = self._seed_one_of_each(db_connection)
        store = PgObservationStore(db_connection)

        fetched = store.fetch_observations(
            station_id=sid,
            parameter="discharge",
            start=_utc(hour=0),
            end=_utc(hour=9),
            qc_status={QcStatus.QC_PASSED, QcStatus.QC_UNCHECKED},
        )

        assert {o.qc_status for o in fetched} == {
            QcStatus.QC_PASSED,
            QcStatus.QC_UNCHECKED,
        }
        assert len(fetched) == 2

    def test_a_single_status_read_is_unchanged(
        self, db_connection: sa.Connection
    ) -> None:
        """The compatibility half, and the one that matters most: 105 existing
        call sites pass a bare `QcStatus` and must behave exactly as before."""
        sid = self._seed_one_of_each(db_connection)
        store = PgObservationStore(db_connection)

        fetched = store.fetch_observations(
            station_id=sid,
            parameter="discharge",
            start=_utc(hour=0),
            end=_utc(hour=9),
            qc_status=QcStatus.QC_PASSED,
        )

        assert len(fetched) == 1
        assert fetched[0].qc_status is QcStatus.QC_PASSED

    def test_no_status_still_returns_everything(
        self, db_connection: sa.Connection
    ) -> None:
        sid = self._seed_one_of_each(db_connection)
        store = PgObservationStore(db_connection)

        fetched = store.fetch_observations(
            station_id=sid,
            parameter="discharge",
            start=_utc(hour=0),
            end=_utc(hour=9),
        )

        assert len(fetched) == 4


class TestFetchLatestObservations:
    @pytest.mark.parametrize("parameter", ["discharge", "water_level"])
    def test_inclusive_window_source_parameter_and_missing(
        self, db_connection: sa.Connection, parameter: str
    ) -> None:
        from dataclasses import replace
        from datetime import timedelta

        sid = _seed_station(db_connection, rng_seed=801, code="LATEST-801")
        absent = _seed_station(db_connection, rng_seed=802, code="LATEST-802")
        store = PgObservationStore(db_connection)
        rng = random.Random(801)
        older = make_observation(
            parameter=parameter, station_id=sid, timestamp=_utc(hour=0), rng=rng
        )
        missing = make_observation(
            parameter=parameter,
            station_id=sid,
            timestamp=_utc(hour=1),
            qc_status=QcStatus.MISSING,
            rng=rng,
        )
        future = make_observation(
            parameter=parameter, station_id=sid, timestamp=_utc(hour=2), rng=rng
        )
        other_parameter = make_observation(
            station_id=sid,
            timestamp=_utc(hour=1),
            parameter="water_level" if parameter == "discharge" else "discharge",
            rng=rng,
        )
        other_source = replace(
            make_observation(
                parameter=parameter, station_id=sid, timestamp=_utc(hour=1), rng=rng
            ),
            source=ObservationSource.MANUAL_IMPORT,
        )
        store.store_observations(
            [older, missing, future, other_parameter, other_source]
        )
        result = store.fetch_latest_observations(
            [sid, absent],
            parameter,
            _utc(hour=0),
            _utc(hour=1),
            source=ObservationSource.MEASURED,
        )
        assert result[sid] is not None
        assert result[sid].id == missing.id
        assert result[sid].value is None
        assert result[absent] is None
        result = store.fetch_latest_observations(
            [sid],
            parameter,
            ensure_utc(_utc(hour=2) + timedelta(seconds=1)),
            _utc(hour=3),
            source=ObservationSource.MEASURED,
        )
        assert result[sid] is None

    @pytest.mark.parametrize("parameter", ["discharge", "water_level"])
    def test_null_safe_delivery_filter_before_limit(
        self, db_connection: sa.Connection, parameter: str
    ) -> None:
        from dataclasses import replace

        from sapphire_flow.types.dhm_delivery import DELIVERY_ID

        sid = _seed_station(db_connection, rng_seed=803, code="LATEST-803")
        store = PgObservationStore(db_connection)
        rng = random.Random(803)
        ordinary = make_observation(
            parameter=parameter, station_id=sid, timestamp=_utc(hour=0), rng=rng
        )
        delivery = replace(
            make_observation(
                parameter=parameter, station_id=sid, timestamp=_utc(hour=1), rng=rng
            ),
            delivery_id=DELIVERY_ID,
        )
        store.store_observations([ordinary, delivery])
        scoped = store.fetch_latest_observations(
            [sid],
            parameter,
            _utc(hour=0),
            _utc(hour=1),
            source=ObservationSource.MEASURED,
            excluded_delivery_ids=frozenset({DELIVERY_ID}),
        )
        admin = store.fetch_latest_observations(
            [sid],
            parameter,
            _utc(hour=0),
            _utc(hour=1),
            source=ObservationSource.MEASURED,
        )
        assert scoped[sid] is not None and scoped[sid].id == ordinary.id
        assert admin[sid] is not None and admin[sid].id == delivery.id


class TestOverviewObservationWindows:
    def test_qc_filter_and_exclusive_start(self, db_connection: sa.Connection) -> None:
        from sapphire_flow.types.observation_read import ObservationWindowStart

        sid = _seed_station(db_connection)
        store = PgObservationStore(db_connection)
        ids = store.store_raw_observations(
            [_raw(sid, hour=0), _raw(sid, hour=1), _raw(sid, hour=2)]
        )
        store.update_qc(ids[0], QcStatus.QC_PASSED, [], qc_rule_version="1")
        store.update_qc(ids[1], QcStatus.QC_PASSED, [], qc_rule_version="1")
        store.update_qc(ids[2], QcStatus.QC_FAILED, [], qc_rule_version="1")
        result = store.fetch_latest_observations(
            [sid],
            "discharge",
            _utc(hour=0),
            _utc(hour=2),
            source=ObservationSource.MEASURED,
            qc_status=QcStatus.QC_PASSED,
            window_start_bound=ObservationWindowStart.EXCLUSIVE,
        )
        assert result[sid].timestamp == _utc(hour=1)
        empty = store.fetch_latest_observations(
            [sid],
            "discharge",
            _utc(hour=1),
            _utc(hour=2),
            source=ObservationSource.MEASURED,
            qc_status=QcStatus.QC_PASSED,
            window_start_bound=ObservationWindowStart.EXCLUSIVE,
        )
        assert empty[sid] is None
