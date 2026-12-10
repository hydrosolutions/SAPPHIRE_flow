from __future__ import annotations

import json
import re
from dataclasses import asdict, replace
from datetime import timedelta
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from sapphire_flow.db.metadata import (
    measurement_feed_evidence,
    observations,
    provisional_discharge_permissions,
    provisional_discharges,
    rating_curves,
    rating_reference_proofs,
)
from sapphire_flow.services.level_correction_apply import RatingGapError
from sapphire_flow.services.provisional_discharge import convert_provisional_discharge
from sapphire_flow.store.observation_store import PgObservationStore
from sapphire_flow.store.provisional_discharge_store import PgProvisionalDischargeStore
from sapphire_flow.store.rating_curve_store import PgRatingCurveStore
from sapphire_flow.store.rating_reference_store import PgRatingReferenceStore
from sapphire_flow.store.station_store import PgStationStore
from sapphire_flow.types.ids import StationId
from sapphire_flow.types.rating_reference import (
    MeasurementFeedEvidence,
    RatingReferenceProof,
    canonical_content,
    content_digest,
    measurement_snapshot,
)
from sapphire_flow.types.tenant import DEFAULT_TENANT_ID
from tests.conftest import make_station_config
from tests.integration.legacy_ratings import store_legacy_rating_curve
from tests.integration.legacy_stations import legacy_station_columns
from tests.unit.services.level_correction_seam_support import (
    BEFORE_EXPIRY,
    fixed_correction,
)
from tests.unit.services.test_provisional_discharge import NOW, convert, inputs

if TYPE_CHECKING:
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.ids import TenantId
    from sapphire_flow.types.observation import Observation
    from sapphire_flow.types.provisional_discharge import ProvisionalDischarge
    from sapphire_flow.types.rating_curve import RatingCurve


def seed_reference(
    conn: sa.Connection,
    table: sa.Table,
    evidence: MeasurementFeedEvidence | RatingReferenceProof,
) -> None:
    content = canonical_content(asdict(evidence))
    values = {
        name: getattr(evidence, name) for name in ("id", "tenant_id", "station_id")
    }
    parent = (
        "observation_id"
        if table.name == "measurement_feed_evidence"
        else "rating_curve_id"
    )
    values[parent] = getattr(evidence, parent)
    if table.name == "rating_reference_proofs" and "reference_basis" in {
        column["name"] for column in sa.inspect(conn).get_columns(table.name)
    }:
        values["reference_basis"] = "verified"
    conn.execute(
        sa.insert(table).values(
            **values, content=content, fingerprint=content_digest(content)
        )
    )


def seed(
    conn: sa.Connection,
    *,
    tenant_id: TenantId = DEFAULT_TENANT_ID,
    observed_at: UtcDatetime | None = None,
    value: float | None = None,
) -> tuple[Observation, RatingCurve, MeasurementFeedEvidence, RatingReferenceProof]:
    obs, curve, feed, proof = inputs()
    obs = replace(obs, id=uuid4())
    if observed_at is not None:
        obs = replace(obs, timestamp=observed_at)
    if value is not None:
        obs = replace(obs, value=value)
    station = make_station_config(
        station_id=obs.station_id, code=str(uuid4()), tenant_id=tenant_id
    )
    feed = replace(
        feed,
        tenant_id=station.tenant_id,
        observation_id=obs.id,
        measurement=measurement_snapshot(obs),
    )
    proof = replace(proof, tenant_id=station.tenant_id)
    with legacy_station_columns(conn):
        PgStationStore(conn).store_station(station)
    if sa.inspect(conn).has_table("rating_selections"):
        PgRatingCurveStore(conn).store_rating_curve(curve)
    else:
        store_legacy_rating_curve(conn, curve)
    PgObservationStore(conn).store_observations([obs])
    seed_reference(conn, measurement_feed_evidence, feed)
    seed_reference(conn, rating_reference_proofs, proof)
    return obs, curve, feed, proof


def permit_fixture(conn: sa.Connection, tenant_id: TenantId) -> None:
    # Disposable owner seed only. No application writer or production grant exists.
    conn.execute(
        sa.insert(provisional_discharge_permissions).values(
            tenant_id=tenant_id,
            state="enabled",
            permission_reference="fixture-only",
            inventory_digest="a" * 64,
        )
    )


def raw_values(result: ProvisionalDischarge) -> dict[str, object]:
    return {
        name: getattr(result, name)
        for name in (
            "fingerprint",
            "tenant_id",
            "station_id",
            "observation_id",
            "rating_curve_id",
            "feed_evidence_id",
            "reference_proof_id",
            "discharge",
            "content",
        )
    }


class TestProvisionalDischargeStore:
    def test_missing_gate_refuses_store_and_direct_sql(
        self, db_connection: sa.Connection
    ) -> None:
        args = seed(db_connection)
        result = convert(*args)
        with (
            pytest.raises(sa.exc.DBAPIError, match="activation is disabled"),
            db_connection.begin_nested(),
        ):
            PgProvisionalDischargeStore(db_connection).store_provisional_discharge(
                result, captured_at=NOW
            )
        with (
            pytest.raises(sa.exc.DBAPIError, match="activation is disabled"),
            db_connection.begin_nested(),
        ):
            db_connection.execute(
                sa.insert(provisional_discharges).values(
                    **raw_values(result), captured_at=NOW
                )
            )

    def test_idempotency_and_ordinary_read_isolation(
        self, db_connection: sa.Connection
    ) -> None:
        args = seed(db_connection)
        result = convert(*args)
        permit_fixture(db_connection, result.tenant_id)
        store = PgProvisionalDischargeStore(db_connection)
        first = store.store_provisional_discharge(result, captured_at=NOW)
        assert (
            store.store_provisional_discharge(
                result, captured_at=NOW + timedelta(hours=1)
            )
            == first
        )
        assert (
            db_connection.scalar(
                sa.select(sa.func.count()).select_from(provisional_discharges)
            )
            == 1
        )
        ordinary = PgObservationStore(db_connection).fetch_observations(
            result.station_id,
            "discharge",
            NOW - timedelta(days=1),
            NOW + timedelta(days=1),
        )
        assert ordinary == []
        assert db_connection.scalar(sa.select(observations.c.value)) == args[0].value

    def test_correction_lineage_is_stored_and_round_trips(
        self, db_connection: sa.Connection
    ) -> None:
        """M6a: the writer stores the corrected value and the record id; with
        no correction the stored row is what it always was."""
        obs, curve, feed, proof = seed(db_connection, observed_at=BEFORE_EXPIRY)
        permit_fixture(db_connection, feed.tenant_id)
        record = fixed_correction(curve)
        corrected = convert_provisional_discharge(
            observation=obs,
            curves=[curve],
            feed_evidence=feed,
            reference_proof=proof,
            at=NOW,
            correction=record,
        )
        store = PgProvisionalDischargeStore(db_connection)
        with pytest.raises(ValueError, match="disagreement"):
            store.store_provisional_discharge(corrected, captured_at=NOW)
        fingerprint = store.store_provisional_discharge(
            corrected, captured_at=NOW, correction=record
        )
        stored = store.fetch_provisional_discharge(fingerprint)
        assert stored == corrected
        assert stored is not None
        assert stored.discharge == pytest.approx(10.0 + (1.5 + 0.10 - 1.0) * 10.0)
        assert json.loads(stored.content)["level_correction"]["record_id"] == str(
            record.id
        )
        plain = convert(obs, curve, feed, proof)
        assert "level_correction" not in json.loads(plain.content)
        assert plain.fingerprint != corrected.fingerprint
        assert store.store_provisional_discharge(plain, captured_at=NOW) == (
            plain.fingerprint
        )

    def test_writer_refuses_gap_and_foreign_station_records(
        self, db_connection: sa.Connection
    ) -> None:
        obs, curve, feed, proof = seed(db_connection, observed_at=BEFORE_EXPIRY)
        permit_fixture(db_connection, feed.tenant_id)
        store = PgProvisionalDischargeStore(db_connection)
        foreign = replace(fixed_correction(curve), station_id=StationId(uuid4()))
        corrected = convert_provisional_discharge(
            observation=obs,
            curves=[curve],
            feed_evidence=feed,
            reference_proof=proof,
            at=NOW,
            correction=fixed_correction(curve),
        )
        with pytest.raises(ValueError, match="different station"):
            store.store_provisional_discharge(
                corrected, captured_at=NOW, correction=foreign
            )

    def test_writer_refuses_a_correction_on_a_measurement_after_expiry(
        self, db_connection: sa.Connection
    ) -> None:
        late, curve, feed, proof = seed(db_connection)  # measured after expiry
        permit_fixture(db_connection, feed.tenant_id)
        with pytest.raises(RatingGapError, match="curve_expired"):
            PgProvisionalDischargeStore(db_connection).store_provisional_discharge(
                convert(late, curve, feed, proof),
                captured_at=NOW,
                correction=fixed_correction(curve),
            )

    @pytest.mark.parametrize(
        "change",
        [
            {"station_id": "00000000-0000-4000-8000-000000000000"},
            {"effective_offset_m": 0.5},
            {"slope": None},
            {"offset_m": None},
            {"method": "linear", "slope": 0.1, "pivot_stage_m": None},
            {
                "method": "linear",
                "slope": 0.1,
                "pivot_stage_m": 1.0,
                "range_min_m": None,
                "range_max_m": None,
            },
            {
                "method": "linear",
                "slope": 5e-324,
                "pivot_stage_m": 1.0,
                "range_min_m": 0.0,
                "range_max_m": 1.0,
            },
            {"valid_to": "2025-01-02T00:00:00+00:00"},
            {"extra": 1},
        ],
        ids=lambda c: "-".join(c),
    )
    def test_trigger_refuses_every_malformed_key(
        self, db_connection: sa.Connection, change: dict[str, object]
    ) -> None:
        """The trigger runs the capture guard's validation: a missing field would
        make LEAST/GREATEST ignore a NULL, so none may reach the corrected-level
        range check."""
        document = self.corrected_document(db_connection)
        for name, value in change.items():
            if value is None and name in {"slope", "offset_m"}:
                del document["level_correction"][name]
            else:
                document["level_correction"][name] = value
        self.insert_refused(db_connection, canonical_content(document))

    @pytest.mark.parametrize("variant", ["overflow", "duplicate-key"])
    def test_trigger_refuses_raw_text_variants(
        self, db_connection: sa.Connection, variant: str
    ) -> None:
        text = canonical_content(self.corrected_document(db_connection))
        field = "effective_offset_m" if variant == "overflow" else "slope"
        found = re.search(rf'"{field}":[^,}}]+', text)
        assert found is not None
        replacement = (
            f'"{field}":1e400'
            if variant == "overflow"
            else f"{found.group(0)},{found.group(0)}"
        )
        self.insert_refused(db_connection, text.replace(found.group(0), replacement, 1))

    def test_trigger_refuses_a_key_on_a_measurement_after_the_rating_expired(
        self, db_connection: sa.Connection
    ) -> None:
        obs, curve, feed, proof = seed(db_connection)  # measured after expiry
        permit_fixture(db_connection, feed.tenant_id)
        plain = convert(obs, curve, feed, proof)
        document = json.loads(plain.content)
        document["level_correction"] = (
            fixed_correction(curve).freeze(proof.offset_m).to_evidence()
        )
        content = canonical_content(document)
        values = raw_values(plain) | {
            "content": content,
            "fingerprint": content_digest(content),
        }
        with (
            pytest.raises(sa.exc.DBAPIError, match="invalid level correction"),
            db_connection.begin_nested(),
        ):
            db_connection.execute(
                sa.insert(provisional_discharges).values(**values, captured_at=NOW)
            )

    def corrected_document(self, conn: sa.Connection) -> dict[str, Any]:
        obs, curve, feed, proof = seed(conn, observed_at=BEFORE_EXPIRY)
        permit_fixture(conn, feed.tenant_id)
        self.corrected = convert_provisional_discharge(
            observation=obs,
            curves=[curve],
            feed_evidence=feed,
            reference_proof=proof,
            at=NOW,
            correction=fixed_correction(curve),
        )
        return json.loads(self.corrected.content)

    def insert_refused(self, conn: sa.Connection, content: str) -> None:
        values = raw_values(self.corrected) | {
            "content": content,
            "fingerprint": content_digest(content),
        }
        with (
            pytest.raises(sa.exc.DBAPIError, match="invalid level correction"),
            conn.begin_nested(),
        ):
            conn.execute(
                sa.insert(provisional_discharges).values(**values, captured_at=NOW)
            )

    def test_trigger_range_checks_the_corrected_level(
        self, db_connection: sa.Connection
    ) -> None:
        """Raw frame level below the curve (0.95 m), corrected into it (1.05 m):
        valid for the seam, and no longer rejected by the trigger."""
        obs, curve, feed, proof = seed(
            db_connection, observed_at=BEFORE_EXPIRY, value=0.95
        )
        permit_fixture(db_connection, feed.tenant_id)
        record = fixed_correction(curve, offset_m=0.10, range_min_m=0.0)
        corrected = convert_provisional_discharge(
            observation=obs,
            curves=[curve],
            feed_evidence=feed,
            reference_proof=proof,
            at=NOW,
            correction=record,
        )
        assert corrected.discharge == pytest.approx(10.5)
        PgProvisionalDischargeStore(db_connection).store_provisional_discharge(
            corrected, captured_at=NOW, correction=record
        )

    @pytest.mark.parametrize(
        "qc_change",
        [
            pytest.param({"qc_status": "raw"}, id="raw"),
            pytest.param({"qc_status": "qc_unchecked"}, id="unchecked"),
            pytest.param({"qc_status": "qc_failed"}, id="failed"),
            pytest.param({"qc_status": "qc_suspect"}, id="suspect"),
            pytest.param({"qc_status": "missing", "value": None}, id="missing"),
            pytest.param({"qc_rule_version": None}, id="passed-no-generation"),
            pytest.param({"qc_flags": []}, id="passed-no-rules"),
            pytest.param(
                {
                    "qc_flags": [
                        {
                            "rule_id": "range_check",
                            "rule_version": "1",
                            "status": "qc_failed",
                        }
                    ]
                },
                id="passed-with-failing-rule",
            ),
        ],
    )
    def test_persisted_not_caller_qc_is_authority(
        self, db_connection: sa.Connection, qc_change: dict[str, object]
    ) -> None:
        args = seed(db_connection)
        result = convert(*args)
        permit_fixture(db_connection, result.tenant_id)
        db_connection.execute(sa.update(observations).values(**qc_change))
        with pytest.raises(ValueError, match="QC"):
            PgProvisionalDischargeStore(db_connection).store_provisional_discharge(
                result, captured_at=NOW
            )
        with (
            pytest.raises(sa.exc.DBAPIError, match="disagreement"),
            db_connection.begin_nested(),
        ):
            db_connection.execute(
                sa.insert(provisional_discharges).values(
                    **raw_values(result), captured_at=NOW
                )
            )

        assert (
            db_connection.scalar(
                sa.select(sa.func.count()).select_from(provisional_discharges)
            )
            == 0
        )

    def test_changed_qc_appends_without_reapproving_feed(
        self, db_connection: sa.Connection
    ) -> None:
        obs, curve, feed, proof = seed(db_connection)
        first = convert(obs, curve, feed, proof)
        permit_fixture(db_connection, first.tenant_id)
        store = PgProvisionalDischargeStore(db_connection)
        store.store_provisional_discharge(first, captured_at=NOW)
        db_connection.execute(
            sa.update(observations).values(qc_rule_version="level-v2")
        )
        second = convert(replace(obs, qc_rule_version="level-v2"), curve, feed, proof)
        store.store_provisional_discharge(second, captured_at=NOW)
        assert first.discharge == second.discharge
        assert first.fingerprint != second.fingerprint
        assert (
            db_connection.scalar(
                sa.select(sa.func.count()).select_from(provisional_discharges)
            )
            == 2
        )

    def test_restatement_requires_new_feed_evidence(
        self, db_connection: sa.Connection
    ) -> None:
        obs, curve, feed, proof = seed(db_connection)
        first = convert(obs, curve, feed, proof)
        permit_fixture(db_connection, first.tenant_id)
        store = PgProvisionalDischargeStore(db_connection)
        store.store_provisional_discharge(first, captured_at=NOW)
        db_connection.execute(sa.update(observations).values(value=1.6))
        with pytest.raises(ValueError, match="measurement"):
            store.store_provisional_discharge(first, captured_at=NOW)
        changed = replace(obs, value=1.6)
        new_feed = replace(feed, id=uuid4(), measurement=measurement_snapshot(changed))
        seed_reference(db_connection, measurement_feed_evidence, new_feed)
        store.store_provisional_discharge(
            convert(changed, curve, new_feed, proof), captured_at=NOW
        )
        assert (
            db_connection.scalar(
                sa.select(sa.func.count()).select_from(provisional_discharges)
            )
            == 2
        )

    def test_curve_restatement_refuses_old_proof(
        self, db_connection: sa.Connection
    ) -> None:
        args = seed(db_connection)
        result = convert(*args)
        permit_fixture(db_connection, result.tenant_id)
        db_connection.execute(sa.update(rating_curves).values(version=2))
        with pytest.raises(ValueError, match="curve"):
            PgProvisionalDischargeStore(db_connection).store_provisional_discharge(
                result, captured_at=NOW
            )
        with (
            pytest.raises(sa.exc.DBAPIError, match="disagreement"),
            db_connection.begin_nested(),
        ):
            db_connection.execute(
                sa.insert(provisional_discharges).values(
                    **raw_values(result), captured_at=NOW
                )
            )

    @pytest.mark.parametrize(
        "table",
        [
            measurement_feed_evidence,
            rating_reference_proofs,
            provisional_discharges,
            provisional_discharge_permissions,
        ],
    )
    @pytest.mark.parametrize("operation", ["UPDATE", "DELETE"])
    def test_owner_mutation_refused(
        self, db_connection: sa.Connection, table: sa.Table, operation: str
    ) -> None:
        args = seed(db_connection)
        result = convert(*args)
        permit_fixture(db_connection, result.tenant_id)
        PgProvisionalDischargeStore(db_connection).store_provisional_discharge(
            result, captured_at=NOW
        )
        sql = (
            f"DELETE FROM {table.name}"
            if operation == "DELETE"
            else f"UPDATE {table.name} SET "
            f"{list(table.c)[0].name} = {list(table.c)[0].name}"
        )
        with pytest.raises(sa.exc.DBAPIError, match="immutable"):
            db_connection.execute(sa.text(sql))


class TestRatingReferenceStore:
    def test_reads_exact_protected_evidence(self, db_connection: sa.Connection) -> None:
        _, _, feed, proof = seed(db_connection)
        store = PgRatingReferenceStore(db_connection)
        assert store.fetch_feed_evidence(feed.id) == feed
        assert store.fetch_reference_proof(proof.id) == proof
        assert store.fetch_reference_proof(uuid4()) is None

    def test_foreign_tenant_fails_composite_constraint(
        self, db_connection: sa.Connection
    ) -> None:
        _, _, feed, _ = seed(db_connection)
        foreign = replace(feed, id=uuid4(), tenant_id=uuid4())
        with pytest.raises(sa.exc.IntegrityError, match="foreign key"):
            seed_reference(db_connection, measurement_feed_evidence, foreign)

    def test_fingerprint_disagreement_fails_sql(
        self, db_connection: sa.Connection
    ) -> None:
        args = seed(db_connection)
        result = convert(*args)
        permit_fixture(db_connection, result.tenant_id)
        values = raw_values(result) | {"fingerprint": "0" * 64}
        with pytest.raises(sa.exc.IntegrityError, match="digest"):
            db_connection.execute(
                sa.insert(provisional_discharges).values(**values, captured_at=NOW)
            )

    def test_changed_proof_same_discharge_appends(
        self, db_connection: sa.Connection
    ) -> None:
        obs, curve, feed, proof = seed(db_connection)
        first = convert(obs, curve, feed, proof)
        permit_fixture(db_connection, first.tenant_id)
        store = PgProvisionalDischargeStore(db_connection)
        store.store_provisional_discharge(first, captured_at=NOW)
        revised_proof = replace(proof, id=uuid4(), evidence_reference="new-evidence")
        seed_reference(db_connection, rating_reference_proofs, revised_proof)
        second = convert(obs, curve, feed, revised_proof)
        store.store_provisional_discharge(second, captured_at=NOW)
        assert first.discharge == second.discharge
        assert first.fingerprint != second.fingerprint
        db_connection.execute(
            sa.update(observations).values(value=9.0, qc_status="raw")
        )
        assert store.fetch_provisional_discharge(first.fingerprint) == first
        assert store.fetch_provisional_discharge(second.fingerprint) == second

    def test_changed_curve_same_output_appends(
        self, db_connection: sa.Connection
    ) -> None:
        from sapphire_flow.types.rating_reference import curve_snapshot

        obs, curve, feed, proof = seed(db_connection)
        first = convert(obs, curve, feed, proof)
        permit_fixture(db_connection, first.tenant_id)
        store = PgProvisionalDischargeStore(db_connection)
        store.store_provisional_discharge(first, captured_at=NOW)
        revised_curve = replace(curve, version=2)
        db_connection.execute(sa.update(rating_curves).values(version=2))
        revised_proof = replace(proof, id=uuid4(), curve=curve_snapshot(revised_curve))
        seed_reference(db_connection, rating_reference_proofs, revised_proof)
        second = convert(obs, revised_curve, feed, revised_proof)
        store.store_provisional_discharge(second, captured_at=NOW)
        assert first.discharge == second.discharge
        assert first.fingerprint != second.fingerprint
        assert store.fetch_provisional_discharge(first.fingerprint) == first

    def test_explicit_disabled_gate_refuses(self, db_connection: sa.Connection) -> None:
        result = convert(*seed(db_connection))
        db_connection.execute(
            sa.insert(provisional_discharge_permissions).values(
                tenant_id=result.tenant_id
            )
        )
        with pytest.raises(sa.exc.DBAPIError, match="activation is disabled"):
            PgProvisionalDischargeStore(db_connection).store_provisional_discharge(
                result, captured_at=NOW
            )

    def test_direct_sql_cannot_substitute_proof(
        self, db_connection: sa.Connection
    ) -> None:
        obs, curve, feed, proof = seed(db_connection)
        first = convert(obs, curve, feed, proof)
        permit_fixture(db_connection, first.tenant_id)
        second_proof = replace(proof, id=uuid4(), evidence_reference="other-proof")
        seed_reference(db_connection, rating_reference_proofs, second_proof)
        values = raw_values(first) | {"reference_proof_id": second_proof.id}
        with pytest.raises(sa.exc.DBAPIError, match="disagreement"):
            db_connection.execute(
                sa.insert(provisional_discharges).values(**values, captured_at=NOW)
            )


class TestProvisionalWritePermission:
    def test_owner_can_disable_but_not_reenable(
        self, db_connection: sa.Connection
    ) -> None:
        result = convert(*seed(db_connection))
        permit_fixture(db_connection, result.tenant_id)
        store = PgProvisionalDischargeStore(db_connection)
        store.store_provisional_discharge(result, captured_at=NOW)
        db_connection.execute(
            sa.update(provisional_discharge_permissions).values(state="disabled")
        )
        with (
            pytest.raises(sa.exc.DBAPIError, match="activation is disabled"),
            db_connection.begin_nested(),
        ):
            store.store_provisional_discharge(result, captured_at=NOW)
        with (
            pytest.raises(sa.exc.DBAPIError, match="immutable"),
            db_connection.begin_nested(),
        ):
            db_connection.execute(
                sa.update(provisional_discharge_permissions).values(state="enabled")
            )
        assert (
            db_connection.scalar(sa.select(provisional_discharge_permissions.c.state))
            == "disabled"
        )

    def test_disable_cannot_rewrite_permission_metadata(
        self, db_connection: sa.Connection
    ) -> None:
        result = convert(*seed(db_connection))
        permit_fixture(db_connection, result.tenant_id)
        with pytest.raises(sa.exc.DBAPIError, match="immutable"):
            db_connection.execute(
                sa.update(provisional_discharge_permissions).values(
                    state="disabled", permission_reference="changed-proof"
                )
            )

    @pytest.mark.parametrize("writer", ["store", "sql"])
    def test_future_capture_cannot_expire_a_current_curve(
        self,
        db_connection: sa.Connection,
        writer: str,
    ) -> None:
        from sapphire_flow.services.provisional_discharge import (
            convert_provisional_discharge,
        )
        from sapphire_flow.types.rating_reference import curve_snapshot

        obs, curve, feed, proof = seed(db_connection)
        actual_now = db_connection.scalar(sa.select(sa.func.clock_timestamp()))
        current_curve = replace(curve, valid_to=actual_now + timedelta(days=1))
        db_connection.execute(
            sa.update(rating_curves).values(valid_to=current_curve.valid_to)
        )
        current_proof = replace(proof, id=uuid4(), curve=curve_snapshot(current_curve))
        seed_reference(db_connection, rating_reference_proofs, current_proof)
        future_capture = actual_now + timedelta(days=2)
        result = convert_provisional_discharge(
            observation=obs,
            curves=[current_curve],
            feed_evidence=feed,
            reference_proof=current_proof,
            at=future_capture,
        )
        permit_fixture(db_connection, result.tenant_id)
        if writer == "store":
            with pytest.raises(ValueError, match="future"):
                PgProvisionalDischargeStore(db_connection).store_provisional_discharge(
                    result, captured_at=future_capture
                )
        else:
            with (
                pytest.raises(sa.exc.DBAPIError, match="future"),
                db_connection.begin_nested(),
            ):
                db_connection.execute(
                    sa.insert(provisional_discharges).values(
                        **raw_values(result), captured_at=future_capture
                    )
                )
        assert (
            db_connection.scalar(sa.select(rating_curves.c.valid_to))
            == current_curve.valid_to
        )

    def test_current_database_capture_is_allowed(
        self, db_connection: sa.Connection
    ) -> None:
        result = convert(*seed(db_connection))
        permit_fixture(db_connection, result.tenant_id)
        actual_now = db_connection.scalar(sa.select(sa.func.clock_timestamp()))
        assert (
            PgProvisionalDischargeStore(db_connection).store_provisional_discharge(
                result, captured_at=actual_now
            )
            == result.fingerprint
        )


class TestPersistedCurveChronology:
    @pytest.mark.parametrize("position", ["before", "start", "within", "expired"])
    @pytest.mark.parametrize("writer", ["store", "sql"])
    def test_original_validity_start_is_not_waived(
        self,
        db_connection: sa.Connection,
        position: str,
        writer: str,
    ) -> None:
        import json

        obs, curve, feed, proof = seed(db_connection)
        candidate = convert(obs, curve, feed, proof)
        timestamp = {
            "before": curve.valid_from - timedelta(microseconds=1),
            "start": curve.valid_from,
            "within": curve.valid_from + timedelta(days=1),
            "expired": curve.valid_to + timedelta(days=1),
        }[position]
        obs = replace(obs, timestamp=timestamp)
        db_connection.execute(sa.update(observations).values(timestamp=timestamp))
        feed = replace(feed, id=uuid4(), measurement=measurement_snapshot(obs))
        seed_reference(db_connection, measurement_feed_evidence, feed)
        document = json.loads(candidate.content)
        document["measurement"] = json.loads(feed.measurement.content)
        document["feed_evidence"] = asdict(feed)
        content = canonical_content(document)
        candidate = replace(
            candidate,
            measurement=feed.measurement,
            feed_evidence_id=feed.id,
            content=content,
            fingerprint=content_digest(content),
        )
        permit_fixture(db_connection, candidate.tenant_id)

        def write() -> None:
            if writer == "store":
                PgProvisionalDischargeStore(db_connection).store_provisional_discharge(
                    candidate, captured_at=NOW
                )
            else:
                db_connection.execute(
                    sa.insert(provisional_discharges).values(
                        **raw_values(candidate), captured_at=NOW
                    )
                )

        if position == "before":
            with (
                pytest.raises(
                    (ValueError, sa.exc.DBAPIError),
                    match="before curve validity|disagreement",
                ),
                db_connection.begin_nested(),
            ):
                write()
        else:
            write()
            assert (
                PgProvisionalDischargeStore(db_connection).fetch_provisional_discharge(
                    candidate.fingerprint
                )
                == candidate
            )
        assert (
            db_connection.scalar(sa.select(sa.func.count()).select_from(observations))
            == 1
        )
        assert (
            db_connection.scalar(sa.select(observations.c.parameter)) == "water_level"
        )
        assert db_connection.scalar(sa.select(observations.c.timestamp)) == timestamp
        assert (
            db_connection.scalar(sa.select(rating_curves.c.valid_from))
            == curve.valid_from
        )
        assert (
            db_connection.scalar(sa.select(rating_curves.c.valid_to)) == curve.valid_to
        )
