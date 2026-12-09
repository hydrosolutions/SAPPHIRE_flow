from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import date, timedelta
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
import sqlalchemy as sa

from sapphire_flow.adapters.dhm_files import parse_rating_tables
from sapphire_flow.db.metadata import (
    audit_log,
    rating_delivery_files,
    rating_selections,
)
from sapphire_flow.services.rating_delivery import admit_rating_deliveries
from sapphire_flow.store.observation_store import PgObservationStore
from sapphire_flow.store.rating_curve_store import PgRatingCurveStore
from sapphire_flow.store.rating_derived_store import PgRatingDerivedStore
from sapphire_flow.store.rating_reference_store import PgProtectedReferenceWriter
from sapphire_flow.store.rating_selection_store import PgRatingSelectionStore
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import AggregationMethod
from sapphire_flow.types.forecast_period import ForecastPeriodDefinition
from sapphire_flow.types.hindcast_inputs import HistoricalSourcePeriod
from sapphire_flow.types.ids import ObservationId, RatingReferenceProofId
from sapphire_flow.types.rating_reconciliation import RatingHoldReason
from sapphire_flow.types.rating_reference import curve_snapshot
from sapphire_flow.types.time_grid import PeriodLabel, TimeGrid
from tests.conftest import make_observation
from tests.integration.cli.test_import_dhm_delivery import _NOW
from tests.integration.cli.test_rating_only import delivery
from tests.integration.store.test_native_rating_capture_selection import (
    capture,
    native_binding,
)
from tests.integration.store.test_native_rating_capture_selection import (
    source_binding as source_binding,
)
from tests.integration.store.test_rejected_forecast_store import savepoint_factory

if TYPE_CHECKING:
    from sapphire_flow.config.dhm import DhmConfig
    from sapphire_flow.config.provisional_rating import NativeRatingBinding
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.observation import Observation


def test_candidate_isolation_cutoffs_and_backfill(
    db_connection: sa.Connection,
    source_binding: tuple[NativeRatingBinding, DhmConfig, Observation],
) -> None:
    conn = db_connection

    def clock() -> UtcDatetime:
        return ensure_utc(conn.scalar(sa.select(sa.func.clock_timestamp())))

    plain, dhm, _ = source_binding
    plain = native_binding(plain)
    dated = replace(
        plain,
        dated_selection=True,
        native_level_step=timedelta(minutes=30),
        native_level_phase=timedelta(minutes=15),
    )
    measurement = ensure_utc(_NOW + timedelta(minutes=15))
    capture(conn, plain, timestamp=measurement)
    store = PgRatingDerivedStore(savepoint_factory(conn))
    start, end = measurement, ensure_utc(measurement + timedelta(seconds=1))
    [original] = store.reconcile_chunk(plain, dhm, start=start, end=end, at=clock())
    original_cutoff = clock()

    register = PgRatingSelectionStore(conn)
    baseline_id = uuid4()
    register.pin_baseline(
        dated, dhm, event_id=baseline_id, authority="test custody", now=clock()
    )
    with pytest.raises(ValueError, match="cannot be withdrawn"):
        register.append_withdrawal(
            dated,
            dhm,
            event_id=uuid4(),
            target_id=baseline_id,
            authority="test",
            now=clock(),
        )
    before = store.read_current(dated, dhm, start=start, end=end, at=original_cutoff)
    assert {row.fingerprint for row in before} == {original.fingerprint}

    candidate = delivery("new-candidate", date(2026, 12, 1))
    raw = (
        candidate.original.replace(b"01-Jan-1987", b"01-Jan-2026")
        .replace(b"31-Dec-1987", b"31-Dec-2026")
        .replace(b"0.1,3", b"0.1,4")
    )
    candidate = replace(
        candidate,
        original=raw,
        sha256=hashlib.sha256(raw).hexdigest(),
        table=parse_rating_tables(raw.decode()),
    )
    archive = delivery("old-candidate", date(2026, 8, 1))
    with pytest.raises(ValueError, match="candidate mode"):
        admit_rating_deliveries(conn, plain.tenant_id, (candidate,), now=clock())
    assert (
        admit_rating_deliveries(
            conn, plain.tenant_id, (archive, candidate), now=clock(), candidates=True
        )
        == 2
    )
    for binding in (plain, dated):
        [previous] = store.read_current(binding, dhm, start=start, end=end, at=clock())
        assert previous.fingerprint == original.fingerprint
    curves = PgRatingCurveStore(conn)
    assert curves.fetch_curve_at(plain.station_id, _NOW) is None
    [new_curve] = [
        curve
        for curve in curves.fetch_all_curves_for_station(
            plain.station_id, include_dated=True
        )
        if curve.delivery_id == candidate.delivery_id and curve.valid_from.year == 2025
    ]
    reference = replace(
        plain.reference,
        id=RatingReferenceProofId(uuid4()),
        rating_curve_id=new_curve.id,
        curve=curve_snapshot(new_curve),
        verified_at=clock(),
    )
    PgProtectedReferenceWriter(conn).append_reference_evidence(reference)
    file_id = conn.scalar(
        sa.select(rating_delivery_files.c.id).where(
            rating_delivery_files.c.delivery_id == candidate.delivery_id,
        )
    )
    approval_id = uuid4()
    register.append_approval(
        dated,
        dhm,
        event_id=approval_id,
        file_id=file_id,
        reference_id=reference.id,
        target_id=None,
        preliminary=True,
        authority="test exact reference",
        now=clock(),
    )
    after_approval = clock()
    reconciled = store.reconcile_chunk_outcome(
        dated, dhm, start=start, end=end, at=clock()
    )
    assert not reconciled.inserted
    assert {item.reason for item in reconciled.held} == {
        RatingHoldReason.BACKFILL_REQUIRED
    }
    readback = store.read_current_window(
        dated, dhm, start=start, end=end, at=after_approval
    )
    assert readback.records == ()
    assert {item.reason for item in readback.held} == {
        RatingHoldReason.BACKFILL_REQUIRED
    }
    backfill = replace(dated, dated_backfill=True)

    runoff = replace(
        make_observation(
            station_id=plain.station_id,
            parameter="discharge",
            value=12.5,
            timestamp=measurement,
        ),
        id=ObservationId(uuid4()),
        created_at=_NOW,
    )
    PgObservationStore(conn).store_observations([runoff])
    accepted = HistoricalSourcePeriod(
        station_id=plain.station_id,
        source=runoff.source.value,
        parameter="discharge",
        evidence="test native accepted runoff",
        period=ForecastPeriodDefinition(
            grid=TimeGrid(step=timedelta(minutes=30), phase=timedelta(minutes=15)),
            label=PeriodLabel.START,
            aggregation=AggregationMethod.MEAN,
        ),
    )
    covered = replace(backfill, accepted_source_periods=(accepted,))
    assert store.reconcile_chunk(covered, dhm, start=start, end=end, at=clock()) == ()
    daily = replace(
        accepted,
        period=replace(
            accepted.period, grid=TimeGrid(step=timedelta(days=1), phase=timedelta(0))
        ),
    )
    backfill = replace(backfill, accepted_source_periods=(daily,))
    [updated] = store.reconcile_chunk(backfill, dhm, start=start, end=end, at=clock())
    assert updated.fingerprint != original.fingerprint
    assert "rating_approved_as_preliminary" in updated.warnings
    assert json.loads(updated.content)["selection"]["id"] == str(approval_id)
    after_backfill = clock()
    assert (
        store.read_current_window(
            dated, dhm, start=start, end=end, at=after_approval
        ).records
        == ()
    )
    [stored] = store.read_current(dated, dhm, start=start, end=end, at=after_backfill)
    assert stored.fingerprint == updated.fingerprint
    history = conn.scalar(
        sa.select(
            sa.func.station_rating_history(
                plain.tenant_id,
                plain.station_id,
                start,
                end,
                True,
            )
        )
    )
    assert "rating_approved_as_preliminary" in history["samples"][0]["warnings"]
    retry = store.reconcile_chunk_outcome(
        backfill, dhm, start=start, end=end, at=clock()
    )
    assert not retry.inserted
    audits = conn.scalars(
        sa.select(audit_log.c.detail).where(
            audit_log.c.target_id == str(plain.station_id),
            audit_log.c.detail["explicit_backfill"].as_boolean().is_(True),
        )
    ).all()
    assert audits
    assert all(
        item["window_start"] == start.isoformat()
        and item["window_end"] == end.isoformat()
        for item in audits
    )

    capture(conn, plain, value=0.25, registered_at=clock(), timestamp=measurement)
    [frozen] = store.read_current(dated, dhm, start=start, end=end, at=after_backfill)
    assert frozen.fingerprint == updated.fingerprint
    register.append_withdrawal(
        dated,
        dhm,
        event_id=uuid4(),
        target_id=approval_id,
        authority="test withdrawal",
        now=clock(),
    )
    assert len(register.events_at(plain.tenant_id, plain.station_id, clock())) == 1

    with pytest.raises(sa.exc.DBAPIError, match="immutable"), conn.begin_nested():
        conn.execute(
            sa.update(rating_selections)
            .where(rating_selections.c.id == baseline_id)
            .values(authority="edit")
        )
