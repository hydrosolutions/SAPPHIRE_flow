"""Plan 545 M6a: frozen level-correction lineage in protected derived evidence.

Covers the capture guard (0080, patched by 0108), both history readers
(`forecast_rating_input_history` 0095, `station_rating_history` 0085) and the
protected provisional writer. Nothing here activates a correction."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa

from sapphire_flow.db.metadata import rating_derived_discharge
from sapphire_flow.store.forecast_store import PgForecastStore
from sapphire_flow.store.level_correction_store import PgLevelCorrectionStore
from sapphire_flow.types.ids import LevelCorrectionId, StationId
from sapphire_flow.types.level_correction import LevelCorrection
from sapphire_flow.types.rating_reference import canonical_content, content_digest
from tests.integration.cli.test_import_dhm_delivery import _NOW
from tests.integration.store.test_forecast_rating_history import _v2_parent
from tests.integration.store.test_native_rating_forecasts import native_pair
from tests.integration.store.test_rejected_forecast_store import savepoint_factory

if TYPE_CHECKING:
    from collections.abc import Callable

    from sapphire_flow.types.forecast import OperationalForecast

# Fixture curve: 0.0 m -> 2 m3/s, 0.1 m -> 3 m3/s (two points, range 0.0-0.1 m).
RAW_IN_RANGE = 0.05
OFFSET = 0.2


def record_for(station_id: StationId, **overrides: object) -> LevelCorrection:
    base: dict[str, object] = {
        "id": LevelCorrectionId(uuid4()),
        "station_id": station_id,
        "method": "constant",
        "offset_m": OFFSET,
        "slope": 0.0,
        "pivot_stage_m": None,
        "range_min_m": 0.0,
        "range_max_m": 0.1,
        "valid_from": _NOW - timedelta(days=30),
        "valid_to": None,
        "basis": "estimated_from_pairs",
        "reason": "paired readings",
        "requested_by": "someone",
        "created_at": _NOW - timedelta(days=30),
        "fit_start": _NOW - timedelta(days=60),
        "fit_end": _NOW - timedelta(days=30),
    }
    base.update(overrides)
    return LevelCorrection(**base)  # type: ignore[arg-type]


def store(conn: sa.Connection, parent: OperationalForecast) -> None:
    PgForecastStore(
        conn,
        data_use=parent.data_use,
        transaction_factory=savepoint_factory(conn),
    ).store_forecast(parent)


def forecast_history(
    conn: sa.Connection, parent: OperationalForecast
) -> dict[str, Any]:
    return conn.scalar(sa.select(sa.func.forecast_rating_input_history(parent.id)))


def station_history(conn: sa.Connection) -> dict[str, Any]:
    rows = conn.execute(sa.select(rating_derived_discharge)).mappings().all()
    first = min(rows, key=lambda r: r["timestamp"])
    last = max(rows, key=lambda r: r["timestamp"])
    return conn.scalar(
        sa.select(
            sa.func.station_rating_history(
                first["tenant_id"],
                first["station_id"],
                first["timestamp"],
                last["timestamp"] + timedelta(hours=1),
                True,
            )
        )
    )


def mutate(**changes: object) -> Callable[[dict[str, Any]], dict[str, Any]]:
    def hook(data: dict[str, Any]) -> dict[str, Any]:
        data["level_correction"].update(changes)
        return data

    return hook


class TestHistoryReaders:
    def test_pre_m6a_row_without_the_key_reads_as_before(
        self, db_connection: sa.Connection
    ) -> None:
        _, parent = native_pair(db_connection, level=RAW_IN_RANGE)
        store(db_connection, parent)
        sample = forecast_history(db_connection, parent)["samples"][0]
        assert sample["discharge"] == pytest.approx(2.5)
        assert sample["warnings"] == ["rating_expired_at_measurement", "qc_unassessed"]
        assert station_history(db_connection)["samples"][0]["value"] == pytest.approx(
            2.5
        )

    def test_correction_crossing_the_table_endpoint_is_read_back(
        self, db_connection: sa.Connection
    ) -> None:
        # Raw 0.05 m is inside the curve; the corrected 0.25 m is above it.
        _, parent = native_pair(
            db_connection,
            level=RAW_IN_RANGE,
            correction=lambda sid: record_for(sid),
            open_curve=True,
        )
        store(db_connection, parent)
        sample = forecast_history(db_connection, parent)["samples"][0]
        assert sample["discharge"] == pytest.approx(2.0 + (RAW_IN_RANGE + OFFSET) * 10)
        assert "extrapolated_above" in sample["warnings"]
        history = station_history(db_connection)["samples"][0]
        assert history["value"] == pytest.approx(sample["discharge"])
        assert "extrapolated_above" in history["warnings"]

    @pytest.mark.parametrize(("level", "offset"), [(RAW_IN_RANGE, 3.1), (3.15, -3.1)])
    def test_a_metre_scale_offset_is_captured_and_read_back_in_full(
        self, db_connection: sa.Connection, level: float, offset: float
    ) -> None:
        """M2d: the guard accepts it, the frozen evidence keeps it, and the history
        reader applies the whole shift (not the old 1 m clamp)."""
        _, parent = native_pair(
            db_connection,
            level=level,
            correction=lambda sid: record_for(
                sid,
                offset_m=offset,
                basis="surveyed_datum",
                surveyed_by="surveyor",
                survey_date=_NOW.date(),
                range_min_m=None,
                range_max_m=None,
                fit_start=None,
                fit_end=None,
            ),
            open_curve=True,
        )
        store(db_connection, parent)
        sample = forecast_history(db_connection, parent)["samples"][0]
        assert sample["discharge"] == pytest.approx(2.0 + (level + offset) * 10)
        assert station_history(db_connection)["samples"][0]["value"] == pytest.approx(
            sample["discharge"]
        )
        evidence = db_connection.scalar(
            sa.text(
                "SELECT (content::jsonb->'level_correction'->>'offset_m')::float8 "
                "FROM rating_derived_discharge"
            )
        )
        assert evidence == offset

    def test_linear_record_with_reference_offset_is_read_back(
        self, db_connection: sa.Connection
    ) -> None:
        _, parent = native_pair(
            db_connection,
            level=0.02,
            offset_m=0.01,
            open_curve=True,
            correction=lambda sid: record_for(
                sid,
                method="linear",
                offset_m=0.01,
                slope=0.2,
                pivot_stage_m=0.05,
                range_min_m=0.0,
                range_max_m=0.1,
            ),
        )
        store(db_connection, parent)
        frame = 0.02 + 0.01
        corrected = frame + 0.01 + 0.2 * (frame - 0.05)
        sample = forecast_history(db_connection, parent)["samples"][0]
        assert sample["discharge"] == pytest.approx(2.0 + corrected * 10)

    def test_row_whose_evidence_dropped_the_key_is_refused_on_read(
        self, db_connection: sa.Connection
    ) -> None:
        """The reader really uses the key: without it the corrected discharge's
        extrapolation flag cannot be reproduced."""

        def drop(data: dict[str, Any]) -> dict[str, Any]:
            del data["level_correction"]
            return data

        _, parent = native_pair(
            db_connection,
            level=RAW_IN_RANGE,
            correction=lambda sid: record_for(sid),
            open_curve=True,
            evidence_hook=drop,
        )
        store(db_connection, parent)
        with pytest.raises(sa.exc.DBAPIError, match="rating history extrapolation"):
            forecast_history(db_connection, parent)

    def test_changed_parameter_changes_the_extrapolation_check(
        self, db_connection: sa.Connection
    ) -> None:
        # Evidence says offset 0.0 although the discharge used 0.2.
        _, parent = native_pair(
            db_connection,
            level=RAW_IN_RANGE,
            correction=lambda sid: record_for(sid),
            open_curve=True,
            evidence_hook=mutate(offset_m=0.0),
        )
        store(db_connection, parent)
        with pytest.raises(sa.exc.DBAPIError, match="rating history extrapolation"):
            forecast_history(db_connection, parent)


def frozen_for(data: dict[str, Any], **overrides: object) -> dict[str, Any]:
    """A valid frozen key for the station of evidence `data`, then `overrides`."""
    record = record_for(StationId(UUID(data["station_id"])))
    return {**record.freeze(0.0).to_evidence(), **overrides}


class TestReaderChecksTheSameShape:
    """Rows the capture guard would refuse (written with triggers off) are refused
    by both readers too: one validation, three callers."""

    def test_gap_rejection_is_readable_through_both_readers(
        self, db_connection: sa.Connection
    ) -> None:
        _, parent = native_pair(
            db_connection,
            level=RAW_IN_RANGE,
            gap_correction=lambda sid: record_for(sid),
        )
        store(db_connection, parent)
        samples = forecast_history(db_connection, parent)["samples"]
        gap = next(s for s in samples if s["discharge"] is None)
        assert gap["rejection"] == "conversion_rejected"
        projected = station_history(db_connection)["samples"]
        assert sorted(x["reason"] for x in projected if x["reason"]) == [
            "conversion_rejected"
        ]

    def test_key_on_an_expired_rating_is_refused_on_read(
        self, db_connection: sa.Connection
    ) -> None:
        _, parent = native_pair(
            db_connection,
            level=RAW_IN_RANGE,
            bypass_guard=True,
            evidence_hook=lambda d: {**d, "level_correction": frozen_for(d)},
        )
        store(db_connection, parent)
        with pytest.raises(sa.exc.DBAPIError, match="invalid level correction"):
            forecast_history(db_connection, parent)

    def test_key_on_a_rating_not_yet_started_is_refused_on_read(
        self, db_connection: sa.Connection
    ) -> None:
        def hook(d: dict[str, Any]) -> dict[str, Any]:
            d["curve"]["valid_from"] = "2099-01-01T00:00:00+00:00"
            d["curve"]["valid_to"] = None
            return {**d, "level_correction": frozen_for(d)}

        _, parent = native_pair(
            db_connection, level=RAW_IN_RANGE, bypass_guard=True, evidence_hook=hook
        )
        store(db_connection, parent)
        with pytest.raises(sa.exc.DBAPIError, match="invalid level correction"):
            forecast_history(db_connection, parent)

    @pytest.mark.parametrize(
        "changes",
        [
            {"method": "bogus"},
            {"slope": 0.1},
            {"effective_offset_m": 0.5},
            {"station_id": "00000000-0000-4000-8000-000000000000"},
        ],
    )
    def test_malformed_key_on_a_rejected_sample_is_refused_on_read(
        self, db_connection: sa.Connection, changes: dict[str, object]
    ) -> None:
        # The null-discharge row was never reached by the old reader checks.
        _, parent = native_pair(
            db_connection,
            level=RAW_IN_RANGE,
            gap_correction=lambda sid: record_for(sid),
            gap_hook=lambda d: {**d, "level_correction": frozen_for(d, **changes)},
            bypass_guard=True,
        )
        store(db_connection, parent)
        with pytest.raises(sa.exc.DBAPIError, match="invalid level correction"):
            forecast_history(db_connection, parent)


class TestStoredRowsStillLoad:
    """Migration 0104 permits any finite pivot/range and any |slope| <= 0.2. The
    conversion limits (slope floor, pivot/range cap) apply when a record is applied,
    never when it is listed."""

    def test_a_persisted_row_below_the_conversion_limits_loads_but_cannot_be_applied(
        self, db_connection: sa.Connection
    ) -> None:
        native_pair(db_connection, open_curve=True)
        station = db_connection.scalar(sa.text("SELECT id FROM stations LIMIT 1"))
        db_connection.execute(
            sa.text(
                "INSERT INTO level_corrections (station_id, method, offset_m, slope, "
                "pivot_stage_m, range_min_m, range_max_m, valid_from, basis, reason, "
                "requested_by, created_at, fit_start, fit_end) VALUES (:s, 'linear', "
                "0.1, 1e-13, 1e300, -1e300, 1e300, '2026-01-01', "
                "'estimated_from_pairs', 'r', 'someone', now(), '2025-01-01', "
                "'2025-06-01')"
            ),
            {"s": station},
        )
        (record,) = PgLevelCorrectionStore(db_connection).fetch_for_station(
            StationId(station)
        )
        assert record.slope == 1e-13
        with pytest.raises(ValueError, match="at least"):
            record.freeze(0.0)


class TestApplyFunction:
    """`level_correction_apply` is NULL-safe and agrees with the Python seam."""

    @staticmethod
    def sql(conn: sa.Connection, level: float, key: dict[str, Any] | None) -> Any:
        return conn.scalar(
            sa.text(
                "SELECT public.level_correction_apply(:level, CAST(:lc AS jsonb), :at)"
            ),
            {
                "level": level,
                "lc": None if key is None else json.dumps(key),
                "at": _NOW,
            },
        )

    @pytest.mark.parametrize(
        "missing", ["offset_m", "slope", "pivot_stage_m", "range_min_m", "range_max_m"]
    )
    def test_missing_numeric_field_gives_null_not_a_clamp(
        self, db_connection: sa.Connection, missing: str
    ) -> None:
        key = frozen_for({"station_id": str(uuid4())})
        key.pop(missing)
        assert self.sql(db_connection, 0.5, key) is None

    @pytest.mark.parametrize(
        "changes",
        [
            {"offset_m": "0.2"},
            {"slope": None},
            {"range_max_m": None},
            {"pivot_stage_m": None, "slope": 0.1},
        ],
    )
    def test_mistyped_or_half_set_fields_give_null(
        self, db_connection: sa.Connection, changes: dict[str, object]
    ) -> None:
        key = {**frozen_for({"station_id": str(uuid4())}), **changes}
        assert self.sql(db_connection, 0.5, key) is None

    def test_absent_key_is_the_identity(self, db_connection: sa.Connection) -> None:
        assert self.sql(db_connection, 0.5, None) == 0.5

    @pytest.mark.parametrize(
        ("pivot", "low", "high"),
        [
            (1e6 + 1, 0.0, 1.0),
            (0.5, -1e6 - 1, 1.0),
            (0.5, 0.0, 1e6 + 1),
            (-1e308, 0, 1),
        ],
    )
    def test_pivot_and_range_cap_is_the_same_in_python_and_sql(
        self, db_connection: sa.Connection, pivot: float, low: float, high: float
    ) -> None:
        """Python refuses to freeze such a record; so does the stored-row check
        (stage 1e308 with pivot -1e308 would overflow Postgres, not Python)."""
        record = record_for(
            StationId(uuid4()),
            method="linear",
            slope=0.1,
            pivot_stage_m=pivot,
            range_min_m=low,
            range_max_m=high,
        )
        with pytest.raises(ValueError, match="within"):
            record.freeze(0.0)
        _, row = _v2_parent(db_connection, open_curve=True)
        data = json.loads(row["content"])
        data["level_correction"] = frozen_for(
            data,
            method="linear",
            slope=0.1,
            pivot_stage_m=pivot,
            range_min_m=low,
            range_max_m=high,
        )
        text = canonical_content(data)
        variant = {**row, "content": text, "fingerprint": content_digest(text)}
        with (
            pytest.raises(sa.exc.DBAPIError, match="invalid level correction"),
            db_connection.begin_nested(),
        ):
            db_connection.execute(sa.insert(rating_derived_discharge).values(**variant))

    @pytest.mark.parametrize("level", [-1e300, -1.0, 0.0, 5e-324, 1e-13, 0.5, 1e300])
    @pytest.mark.parametrize(
        "parameters",
        [
            {"offset_m": 5e-324},
            {"offset_m": -1.0},
            {
                "method": "linear",
                "offset_m": 0.0,
                "slope": 1e-12,
                "pivot_stage_m": 0.0,
                "range_min_m": -1e6,
                "range_max_m": 1e6,
            },
            {
                "method": "linear",
                "offset_m": 0.3,
                "slope": -0.2,
                "pivot_stage_m": 1e-13,
                "range_min_m": -1e6,
                "range_max_m": 1e6,
            },
            {
                "method": "linear",
                "offset_m": 0.0,
                "slope": 0.2,
                "pivot_stage_m": 0.5,
                "range_min_m": 0.4,
                "range_max_m": 0.6,
            },
        ],
    )
    def test_matches_the_python_seam_on_extreme_finite_values(
        self, db_connection: sa.Connection, level: float, parameters: dict[str, Any]
    ) -> None:
        record = record_for(StationId(uuid4()), **parameters)
        expected = level + record.residual_at(level, _NOW)[0]
        got = self.sql(db_connection, level, record.freeze(0.0).to_evidence())
        assert got == pytest.approx(expected, rel=1e-12, abs=1e-300)


class TestEmbeddedCurveIsBoundToTheStoredCurve:
    def test_an_embedded_copy_that_hides_the_expiry_is_refused(
        self, db_connection: sa.Connection
    ) -> None:
        """The stored curve expired; evidence that embeds an open copy of it (to
        make the key look valid) does not agree with the stored row."""
        _, row = _v2_parent(db_connection)  # stored curve is expired
        data = json.loads(row["content"])
        data["curve"]["valid_to"] = None
        data["level_correction"] = frozen_for(data)
        text = canonical_content(data)
        variant = {**row, "content": text, "fingerprint": content_digest(text)}
        with (
            pytest.raises(sa.exc.DBAPIError, match="invalid level correction"),
            db_connection.begin_nested(),
        ):
            db_connection.execute(sa.insert(rating_derived_discharge).values(**variant))

    def test_a_matching_open_stored_curve_is_accepted(
        self, db_connection: sa.Connection
    ) -> None:
        _, row = _v2_parent(db_connection, open_curve=True)
        data = json.loads(row["content"])
        data["level_correction"] = frozen_for(data)
        text = canonical_content(data)
        variant = {**row, "content": text, "fingerprint": content_digest(text)}
        db_connection.execute(sa.insert(rating_derived_discharge).values(**variant))


class TestCaptureGuardText:
    """Variants that only exist as raw JSON text (the dict hook cannot write them)."""

    @pytest.mark.parametrize(
        ("old", "new"),
        [
            ('"effective_offset_m":0.0', '"effective_offset_m":1e400'),
            ('"pivot_stage_m":null', '"pivot_stage_m":1e400'),
            ('"range_max_m":0.1', '"range_max_m":1e999'),
            ('"slope":0.0', '"slope":0.0,"slope":0.0'),
            ('"level_correction":{', '"level_correction":{"station_id":"x",'),
        ],
        ids=[
            "offset-overflow",
            "pivot-overflow",
            "range-overflow",
            "duplicate",
            "dup2",
        ],
    )
    def test_raw_text_variants_are_refused(
        self, db_connection: sa.Connection, old: str, new: str
    ) -> None:
        _, row = _v2_parent(db_connection, open_curve=True)
        data = json.loads(row["content"])
        data["level_correction"] = (
            record_for(row["station_id"]).freeze(0.0).to_evidence()
        )
        text = canonical_content(data)
        assert old in text
        text = text.replace(old, new, 1)
        variant = {**row, "content": text, "fingerprint": content_digest(text)}
        with (
            pytest.raises(sa.exc.DBAPIError, match="invalid level correction"),
            db_connection.begin_nested(),
        ):
            db_connection.execute(sa.insert(rating_derived_discharge).values(**variant))

    def test_linear_pivot_overflow_is_refused(
        self, db_connection: sa.Connection
    ) -> None:
        _, row = _v2_parent(db_connection, open_curve=True)
        data = json.loads(row["content"])
        linear = record_for(
            row["station_id"],
            method="linear",
            offset_m=0.01,
            slope=0.1,
            pivot_stage_m=0.05,
        )
        data["level_correction"] = linear.freeze(0.0).to_evidence()
        text = canonical_content(data).replace(
            '"pivot_stage_m":0.05', '"pivot_stage_m":1e400', 1
        )
        variant = {**row, "content": text, "fingerprint": content_digest(text)}
        with (
            pytest.raises(sa.exc.DBAPIError, match="invalid level correction"),
            db_connection.begin_nested(),
        ):
            db_connection.execute(sa.insert(rating_derived_discharge).values(**variant))


class TestCaptureGuard:
    @pytest.mark.parametrize(
        "changes",
        [
            {"method": "quadratic"},
            {"offset_m": 4.01},
            {"slope": 0.5},
            {"record_id": "not-a-uuid"},
            {"valid_from": "2099-01-01T00:00:00+00:00"},
            {"valid_to": "2000-01-01T00:00:00+00:00"},
            {"valid_from": "2026-01-01T00:00:00"},
            {"range_min_m": None},
            {"range_min_m": 0.5, "range_max_m": 0.1},
            {"pivot_stage_m": 0.05},
            {"effective_offset_m": "0"},
            {"effective_offset_m": 0.5},
            {"station_id": "00000000-0000-4000-8000-000000000000"},
            {
                "method": "linear",
                "slope": 0.1,
                "pivot_stage_m": 0.05,
                "range_min_m": None,
                "range_max_m": None,
            },
        ],
    )
    def test_malformed_lineage_is_refused_at_insert(
        self, db_connection: sa.Connection, changes: dict[str, object]
    ) -> None:
        with pytest.raises(sa.exc.DBAPIError, match="invalid level correction"):
            native_pair(
                db_connection,
                level=RAW_IN_RANGE,
                correction=lambda sid: record_for(sid),
                open_curve=True,
                evidence_hook=mutate(**changes),
            )

    def test_missing_and_extra_lineage_fields_are_refused(
        self, db_connection: sa.Connection
    ) -> None:
        def drop(data: dict[str, Any]) -> dict[str, Any]:
            del data["level_correction"]["slope"]
            return data

        with pytest.raises(sa.exc.DBAPIError, match="invalid level correction"):
            native_pair(
                db_connection,
                level=RAW_IN_RANGE,
                correction=lambda sid: record_for(sid),
                open_curve=True,
                evidence_hook=drop,
            )

    def test_lineage_key_must_be_an_object(self, db_connection: sa.Connection) -> None:
        def scalar(data: dict[str, Any]) -> dict[str, Any]:
            data["level_correction"] = "yes"
            return data

        with pytest.raises(sa.exc.DBAPIError, match="invalid level correction"):
            native_pair(
                db_connection,
                level=RAW_IN_RANGE,
                correction=lambda sid: record_for(sid),
                open_curve=True,
                evidence_hook=scalar,
            )

    def test_v2_capture_row_accepts_the_key_and_still_rejects_unknown_source_keys(
        self, db_connection: sa.Connection
    ) -> None:
        _, row = _v2_parent(db_connection, open_curve=True)
        template = {k: v for k, v in row.items()}
        data = json.loads(template["content"])
        data["level_correction"] = (
            record_for(template["station_id"]).freeze(0.0).to_evidence()
        )
        accepted = {**template, "content": canonical_content(data)}
        accepted["fingerprint"] = content_digest(accepted["content"])
        db_connection.execute(sa.insert(rating_derived_discharge).values(**accepted))

        data["source"]["bogus"] = 1
        rejected = {**template, "content": canonical_content(data)}
        rejected["fingerprint"] = content_digest(rejected["content"])
        with (
            pytest.raises(sa.exc.DBAPIError, match="invalid native capture"),
            db_connection.begin_nested(),
        ):
            db_connection.execute(
                sa.insert(rating_derived_discharge).values(**rejected)
            )
