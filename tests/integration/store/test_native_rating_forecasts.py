from __future__ import annotations

import json
import threading
from dataclasses import asdict, replace
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import polars as pl
import pytest
import sqlalchemy as sa

from sapphire_flow.cli.import_dhm_delivery import (
    build_delivery_curves,
    load_station_metadata,
    register_stations,
)
from sapphire_flow.db.metadata import (
    rating_delivery_curves,
    rating_delivery_files,
    rating_derived_discharge,
)
from sapphire_flow.services.rating_delivery import admit_rating_deliveries
from sapphire_flow.services.rating_derived import derive_rating_sample
from sapphire_flow.services.rating_inputs import merge_rating_days
from sapphire_flow.store.audit_log_store import PgAuditLogStore
from sapphire_flow.store.forecast_store import PgForecastStore
from sapphire_flow.store.observation_store import PgObservationStore
from sapphire_flow.store.rating_curve_store import PgRatingCurveStore
from sapphire_flow.store.rejected_forecast_store import PgRejectedForecastStore
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.store.tenant_store import PgTenantStore
from sapphire_flow.types.enums import ForecastDataUse
from sapphire_flow.types.forecast_lineage import ForecastInputLineage
from sapphire_flow.types.ids import ForecastId, RatingReferenceProofId
from sapphire_flow.types.rating_derived import NativeFeedCustody
from sapphire_flow.types.rating_reference import (
    RatingReferenceProof,
    canonical_content,
    curve_snapshot,
)
from sapphire_flow.types.rejected_forecast import validate_rejected_assignment
from tests.conftest import make_observation
from tests.integration.api.test_dashboard_forecasts import _client, app_overrides_clear
from tests.integration.cli.test_import_dhm_delivery import _CHWRR, _NOW, _ensure_chwrr
from tests.integration.cli.test_rating_only import FIXTURE, delivery
from tests.integration.legacy_ratings import store_legacy_rating_curve
from tests.integration.legacy_stations import legacy_station_columns
from tests.integration.store.test_forecast_store import (
    _make_forecast,
    _seed_artifact,
    _seed_model,
)
from tests.integration.store.test_rejected_forecast_store import (
    _entry,
    savepoint_factory,
)


def native_pair(
    conn: sa.Connection,
    *,
    level: float = 0.2,
    correction: Callable[[StationId], LevelCorrection] | None = None,
    offset_m: float = 0.0,
    open_curve: bool = False,
    bypass_guard: bool = False,
    gap_correction: Callable[[StationId], LevelCorrection] | None = None,
    gap_hook: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    evidence_hook: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> tuple[OperationalForecast, OperationalForecast]:
    tenants = PgTenantStore(conn)
    tenant_id = _ensure_chwrr(tenants)
    with legacy_station_columns(conn):
        register_stations(
            tenants,
            PgStationStore(conn),
            _CHWRR,
            load_station_metadata(FIXTURE / "stations.toml"),
            audit_log_store=PgAuditLogStore(conn),
            now=_NOW,
        )
    original = delivery("native-forecast", date(2026, 9, 8))
    if sa.inspect(conn).has_table("rating_selections"):
        admit_rating_deliveries(conn, tenant_id, (original,), now=_NOW)
        sid = conn.scalar(sa.select(rating_delivery_files.c.station_id))
        curves = PgRatingCurveStore(conn).fetch_all_curves_for_station(sid)
    else:
        # Migration canaries run this fixture before the current column and
        # approval register exist. Seed the original columns at that revision.
        sid = conn.execute(
            sa.text(
                "SELECT id FROM stations WHERE tenant_id = :tenant "
                "AND code = :code AND network = 'dhm'",
            ),
            {"tenant": tenant_id, "code": original.station_code},
        ).scalar_one()
        file_id = uuid4()
        conn.execute(
            sa.insert(rating_delivery_files).values(
                id=file_id,
                tenant_id=tenant_id,
                station_id=sid,
                delivery_id=original.delivery_id,
                delivered_on=original.delivered_on,
                sha256=original.sha256,
                original=original.original,
                admitted_at=_NOW,
            )
        )
        curves = build_delivery_curves(
            sid, original.table, highest_surviving_version=0, now=_NOW
        )
        curves = [replace(curve, delivery_id=original.delivery_id) for curve in curves]
        for curve in curves:
            store_legacy_rating_curve(conn, curve)
            conn.execute(
                sa.insert(rating_delivery_curves).values(
                    file_id=file_id, station_id=sid, rating_curve_id=curve.id
                )
            )
    file = conn.execute(sa.select(rating_delivery_files)).mappings().one()
    curve = max(curves, key=lambda c: c.valid_from)
    if open_curve:
        # A rating still valid at the measurement (a correction needs one): open the
        # PERSISTED curve (owner fixture seed, triggers off), then use that stored
        # state, so the evidence can be bound to the stored row.
        conn.execute(sa.text("SET LOCAL session_replication_role = replica"))
        conn.execute(
            sa.text("UPDATE rating_curves SET valid_to = NULL WHERE id = :id"),
            {"id": curve.id},
        )
        conn.execute(sa.text("SET LOCAL session_replication_role = origin"))
        curve = replace(curve, valid_to=None)
    obs = make_observation(
        station_id=sid, parameter="water_level", value=level, timestamp=_NOW
    )
    PgObservationStore(conn).store_observations([obs])
    custody = NativeFeedCustody(
        tenant_id=tenant_id,
        station_id=sid,
        endpoint="https://example.invalid/levels/",
        api_station_id=1,
        evidence_reference="fixture native custody",
        start=_NOW - timedelta(days=1),
        end=_NOW + timedelta(days=2),
    )
    reference = RatingReferenceProof(
        id=RatingReferenceProofId(uuid4()),
        tenant_id=tenant_id,
        station_id=sid,
        endpoint=custody.endpoint,
        api_station_id=1,
        evidence_reference="fixture reference",
        verified_by="fixture",
        verified_at=_NOW,
        rating_curve_id=curve.id,
        curve=curve_snapshot(curve),
        level_unit="m",
        curve_unit="m",
        level_reference="gauge_zero",
        curve_reference="gauge_zero",
        offset_m=offset_m,
    )
    sample = derive_rating_sample(
        obs,
        curve,
        file_id=file["id"],
        file_sha256=file["sha256"],
        delivered_on="2026-09-08",
        feed=custody,
        reference=reference,
        at=_NOW,
        correction=None if correction is None else correction(sid),
    )
    if evidence_hook is not None:
        sample = replace(
            sample,
            content=canonical_content(evidence_hook(json.loads(sample.content))),
        )
    assert sample.evidence_version == 1 and sample.capture_id is None
    samples = [sample]
    if gap_correction is not None:
        # A second measurement the same day that a record covers on an expired
        # rating: stored as a gap rejection (no discharge, no lineage key).
        later = replace(
            make_observation(
                station_id=sid,
                parameter="water_level",
                value=level,
                timestamp=_NOW + timedelta(hours=1),
            ),
            id=uuid4(),
        )
        PgObservationStore(conn).store_observations([later])
        gap = derive_rating_sample(
            later,
            curve,
            file_id=file["id"],
            file_sha256=file["sha256"],
            delivered_on="2026-09-08",
            feed=custody,
            reference=reference,
            at=_NOW + timedelta(hours=1),
            correction=gap_correction(sid),
        )
        if gap_hook is not None:
            gap = replace(
                gap, content=canonical_content(gap_hook(json.loads(gap.content)))
            )
        samples.append(gap)
    if bypass_guard:
        # Reader-side checks are tested on rows the capture guard would refuse.
        conn.execute(sa.text("SET LOCAL session_replication_role = replica"))
    for stored in samples:
        values = asdict(stored)
        values.pop("warnings")
        values.pop("recorded_at")
        # Keep this v1 fixture usable by the historical 0079 migration test.
        values.pop("capture_id")
        values.pop("evidence_version")
        conn.execute(
            sa.insert(rating_derived_discharge).values(
                **values, fingerprint=stored.fingerprint, captured_at=_NOW
            )
        )
    if bypass_guard:
        conn.execute(sa.text("SET LOCAL session_replication_role = origin"))
    issue = _NOW + timedelta(days=1)
    _, lineage, _ = merge_rating_days(
        pl.DataFrame(), tuple(samples), issue_time=issue, weather_cycle_time=_NOW
    )
    assert lineage is not None and lineage.rating_input is not None
    mid = _seed_model(conn, "native-fixture-" + uuid4().hex)
    aid = _seed_artifact(conn, sid, mid)
    lineage = replace(
        lineage, rating_input=replace(lineage.rating_input, artifact_id=aid)
    )
    ordinary = _make_forecast(sid, mid, aid, issued_at=issue)
    native = replace(
        ordinary,
        id=ForecastId(uuid4()),
        data_use=ForecastDataUse.PROVISIONAL_RATING,
        input_lineage=lineage,
    )
    return ordinary, native


class TestNativeRatingForecasts:
    def test_tolerant_discharge_coverage_roundtrips(
        self, db_connection: sa.Connection
    ) -> None:
        from tests.unit.services.test_native_rating_assembly import (
            _assemble_daily_discharge,
            _run_daily_assembly,
        )

        assembly, adapter, recording, group = _assemble_daily_discharge(
            set(range(10, 16)) | {29}, max_nan=6
        )
        outcome = _run_daily_assembly(assembly, adapter, recording, group)
        assembled = next(iter(outcome.results.values())).forecasts[0]
        _, native = native_pair(db_connection)
        native = replace(
            native,
            input_quality=assembled.input_quality,
            input_quality_flags=assembled.input_quality_flags,
        )
        scoped = PgForecastStore(
            db_connection,
            data_use=ForecastDataUse.PROVISIONAL_RATING,
            transaction_factory=savepoint_factory(db_connection),
        )
        scoped.store_forecast(native)
        restored = scoped.fetch_forecast(native.id)
        assert restored is not None
        assert restored.input_quality_flags == assembled.input_quality_flags
        assert restored.input_quality == assembled.input_quality
        assert restored.input_lineage == native.input_lineage

    def test_success_roundtrip_retry_and_cross_purpose(
        self, db_connection: sa.Connection
    ) -> None:
        conn = db_connection
        ordinary, native = native_pair(conn)
        stored_evidence = conn.execute(
            sa.select(
                rating_derived_discharge.c.capture_id,
                rating_derived_discharge.c.evidence_version,
            )
        ).one()
        assert tuple(stored_evidence) == (None, 1)
        standard = PgForecastStore(conn, transaction_factory=savepoint_factory(conn))
        scoped = PgForecastStore(
            conn,
            data_use=ForecastDataUse.PROVISIONAL_RATING,
            transaction_factory=savepoint_factory(conn),
        )
        assert standard.store_forecast(ordinary) == ordinary.id
        assert scoped.store_forecast(native) == native.id
        assert scoped.store_forecast(native) == native.id
        assert scoped.fetch_forecast(native.id).input_lineage == native.input_lineage
        assert scoped.fetch_forecast(ordinary.id) is None
        assert standard.fetch_forecast(native.id) is None
        with pytest.raises(ValueError, match="purpose|data use|data-use"):
            standard.store_forecast(native)
        with pytest.raises(ValueError, match="purpose|data use|data-use"):
            scoped.store_forecast(ordinary)

    def test_rejection_roundtrip_and_cross_purpose(
        self, db_connection: sa.Connection
    ) -> None:
        conn = db_connection
        _, native = native_pair(conn)
        entry = _entry(
            station_id=native.station_id,
            model_id=native.model_id,
            issued_at=native.issued_at,
        )
        entry = replace(
            entry,
            payload=replace(
                entry.payload,
                model_artifact_id=native.model_artifact_id,
                data_use=native.data_use,
                input_lineage=native.input_lineage,
            ),
        )
        scoped = PgRejectedForecastStore(
            conn, data_use=native.data_use, transaction_factory=savepoint_factory(conn)
        )
        standard = PgRejectedForecastStore(
            conn, transaction_factory=savepoint_factory(conn)
        )
        scoped.write_batch([entry], abandon=threading.Event())
        rows, total = scoped.fetch_rejected_forecasts(
            native.station_id,
            native.issued_at - timedelta(days=1),
            native.issued_at + timedelta(days=1),
        )
        assert total == 1 and rows[0].input_lineage == native.input_lineage
        assert (
            standard.fetch_rejected_forecasts(
                native.station_id,
                native.issued_at - timedelta(days=1),
                native.issued_at + timedelta(days=1),
            )[1]
            == 0
        )
        with pytest.raises(ValueError, match="purpose|data use|data-use"):
            standard.write_batch([entry], abandon=threading.Event())

    def test_wrong_lineage_variants_are_refused(
        self, db_connection: sa.Connection
    ) -> None:
        _, native = native_pair(db_connection)
        expired = ForecastInputLineage(
            transformation_versions=("v1",),
            provisional_discharge_fingerprints=("a" * 64,),
        )
        with pytest.raises(ValueError, match="lineage"):
            replace(native, input_lineage=expired)
        with pytest.raises(ValueError, match="lineage"):
            replace(native, data_use=ForecastDataUse.EXPIRED_RATING_TEST)
        entry = _entry(
            station_id=native.station_id,
            model_id=native.model_id,
            issued_at=native.issued_at,
        )
        with pytest.raises(ValueError, match="lineage"):
            validate_rejected_assignment(
                replace(
                    entry.payload,
                    data_use=ForecastDataUse.PROVISIONAL_RATING,
                    input_lineage=expired,
                ),
                ForecastDataUse.PROVISIONAL_RATING,
            )
        with pytest.raises(ValueError, match="lineage"):
            validate_rejected_assignment(
                replace(
                    entry.payload,
                    data_use=ForecastDataUse.EXPIRED_RATING_TEST,
                    input_lineage=native.input_lineage,
                ),
                ForecastDataUse.EXPIRED_RATING_TEST,
            )

    def test_authenticated_explicit_api_badge_and_default_exclusion(
        self, db_connection: sa.Connection
    ) -> None:
        from sapphire_flow.api.routes import tables

        conn = db_connection
        ordinary, native = native_pair(conn)
        PgForecastStore(
            conn, transaction_factory=savepoint_factory(conn)
        ).store_forecast(ordinary)
        PgForecastStore(
            conn, data_use=native.data_use, transaction_factory=savepoint_factory(conn)
        ).store_forecast(native)
        tables._reflected = None
        client = _client(conn)
        try:
            assert client.get(f"/forecasts/{native.id}/").status_code == 404
            response = client.get(
                f"/forecasts/{native.id}/?data_use=provisional_rating"
            )
            assert response.status_code == 200
            assert (
                "PROVISIONAL" in response.text
                and "rating_expired_at_issue" in response.text
            )
            data = client.get(
                f"/api/v1/forecasts/{native.id}/data.json?data_use=provisional_rating"
            ).json()
            assert data["data_use"] == "provisional_rating"
            assert "rating_expired_at_issue" in data["warnings"]
            assert str(native.id) not in client.get("/forecasts/").text
            assert (
                str(ordinary.id)
                not in client.get("/forecasts/?data_use=provisional_rating").text
            )
            assert client.get("/forecasts/?data_use=unknown").status_code == 422
            assert (
                client.get("/forecasts/?data_use=expired_rating_test").status_code
                == 422
            )
        finally:
            client.close()
            app_overrides_clear()
            tables._reflected = None


if TYPE_CHECKING:
    from collections.abc import Callable

    from sapphire_flow.types.forecast import OperationalForecast
    from sapphire_flow.types.ids import StationId
    from sapphire_flow.types.level_correction import LevelCorrection


def test_invalid_newest_original_block_is_a_barrier(
    db_connection: sa.Connection,
) -> None:
    import hashlib
    import json

    from sapphire_flow.adapters.dhm_files import parse_rating_tables
    from sapphire_flow.config.dhm import DhmBinding, DhmConfig
    from sapphire_flow.config.provisional_rating import NativeRatingBinding
    from sapphire_flow.store.rating_derived_store import PgRatingDerivedStore
    from sapphire_flow.store.rating_reference_store import parse_reference_evidence

    conn = db_connection
    _, native = native_pair(conn)
    source = json.loads(conn.scalar(sa.select(rating_derived_discharge.c.content)))
    reference = parse_reference_evidence(canonical_content(source["reference"]))
    conn.execute(
        sa.text("UPDATE stations SET water_level_unit='m' WHERE id=:id"),
        {"id": native.station_id},
    )
    original = delivery("newer-invalid", date(2026, 10, 4))
    invalid = original.original.replace(b"0.1,3", b"0.1,1")
    newer = replace(
        original,
        original=invalid,
        sha256=hashlib.sha256(invalid).hexdigest(),
        table=parse_rating_tables(invalid.decode()),
    )
    admit_rating_deliveries(conn, reference.tenant_id, (newer,), now=_NOW)
    binding = NativeRatingBinding(
        tenant_id=reference.tenant_id,
        station_id=native.station_id,
        station_code="450",
        model_ids=frozenset({native.model_id}),
        reference=reference,
        custody_start=_NOW,
        custody_end=_NOW + timedelta(days=1),
        custody_reference="fixture",
        reconciliation_days=1,
    )
    dhm = DhmConfig(
        endpoint=reference.endpoint,
        bindings=(
            DhmBinding(
                network="dhm",
                station_code="450",
                api_station_id=reference.api_station_id,
                level_reference="gauge_zero",
            ),
        ),
        max_requests_per_batch=1,
        max_bytes_per_batch=1000,
        max_batch_seconds=30.0,
    )
    store = PgRatingDerivedStore(savepoint_factory(conn))
    with pytest.raises(
        ValueError, match="selected historical rating block is invalid; no fallback"
    ):
        store.reconcile_chunk(
            binding, dhm, start=_NOW, end=_NOW + timedelta(hours=1), at=_NOW
        )
    assert (
        conn.scalar(sa.select(sa.func.count()).select_from(rating_derived_discharge))
        == 1
    )
    assert (
        conn.scalar(
            sa.select(rating_delivery_files.c.original).where(
                rating_delivery_files.c.delivery_id == "newer-invalid"
            )
        )
        == invalid
    )
