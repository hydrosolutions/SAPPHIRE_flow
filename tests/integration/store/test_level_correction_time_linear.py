"""Time-linear level correction (`linear_time`, migration 0110) on a real Postgres:
the stored-row CHECK matrix, the store round trip, and SQL/Python parity for the
validation and the three protected callers."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa

from sapphire_flow.db.metadata import provisional_discharges, rating_derived_discharge
from sapphire_flow.services.provisional_discharge import convert_provisional_discharge
from sapphire_flow.store.level_correction_store import PgLevelCorrectionStore
from sapphire_flow.store.provisional_discharge_store import (
    PgProvisionalDischargeStore,
)
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.ids import StationId
from sapphire_flow.types.level_correction import (
    FrozenLevelCorrection,
    apply_level_correction,
)
from sapphire_flow.types.rating_reference import canonical_content, content_digest
from tests.integration.cli.test_import_dhm_delivery import _NOW
from tests.integration.store.test_level_correction_evidence import (
    RAW_IN_RANGE,
    TestApplyFunction,
    forecast_history,
    mutate,
    record_for,
    station_history,
    store,
)
from tests.integration.store.test_native_rating_forecasts import native_pair
from tests.integration.store.test_provisional_discharge_store import (
    NOW as PROVISIONAL_NOW,
)
from tests.integration.store.test_provisional_discharge_store import (
    permit_fixture,
    raw_values,
    seed,
)
from tests.unit.services.level_correction_seam_support import (
    BEFORE_EXPIRY,
    fixed_correction,
)

START = _NOW - timedelta(days=3)
END = _NOW + timedelta(days=7)
"""`_NOW` sits 30% of the way through the period."""


def drift_for(station_id: StationId, **overrides: object) -> Any:
    return record_for(
        station_id,
        **{
            "method": "linear_time",
            "offset_m": 0.1,
            "offset_end_m": 0.5,
            "range_min_m": None,
            "range_max_m": None,
            "valid_from": START,
            "valid_to": END,
            **overrides,
        },
    )


EXPECTED_OFFSET = 0.1 + (0.5 - 0.1) * ((_NOW - START) / (END - START))


_BASE = {
    "method": "constant",
    "offset_m": 0.1,
    "slope": 0,
    "pivot_stage_m": None,
    "offset_end_m": None,
    "range_min_m": 1.0,
    "range_max_m": 3.0,
    "valid_from": "2026-01-01",
    "valid_to": "2026-02-01",
    "basis": "estimated_from_pairs",
    "fit_start": "2025-01-01",
    "fit_end": "2025-06-01",
    "surveyed_by": None,
    "survey_date": None,
}
_SURVEYED = {
    "basis": "surveyed_datum",
    "fit_start": None,
    "fit_end": None,
    "surveyed_by": "surveyor",
    "survey_date": "2025-12-31",
}
_TIME = {
    "method": "linear_time",
    "offset_end_m": 0.4,
    "range_min_m": None,
    "range_max_m": None,
}
_LINEAR = {"method": "linear", "slope": 0.1, "pivot_stage_m": 2.0}

VALID_ROWS = {
    "constant-estimated": {},
    "constant-surveyed": {**_SURVEYED, "range_min_m": None, "range_max_m": None},
    "linear-estimated": _LINEAR,
    "linear-surveyed": {**_LINEAR, **_SURVEYED},
    "linear_time-estimated": _TIME,
    "linear_time-surveyed": {**_TIME, **_SURVEYED},
    "constant-open-ended": {"valid_to": None},
}
INVALID_ROWS = {
    "linear_time-open-ended": ({**_TIME, "valid_to": None}, "shape"),
    "linear_time-no-end-offset": ({**_TIME, "offset_end_m": None}, "shape"),
    "linear_time-slope": ({**_TIME, "slope": 0.1}, "shape"),
    "linear_time-pivot": ({**_TIME, "pivot_stage_m": 2.0}, "shape"),
    "linear_time-range-estimated": (
        {**_TIME, "range_min_m": 1.0, "range_max_m": 2.0},
        "range",
    ),
    "linear_time-range-surveyed": (
        {**_TIME, **_SURVEYED, "range_min_m": 1.0, "range_max_m": 2.0},
        "range",
    ),
    "linear_time-end-offset-too-big": ({**_TIME, "offset_end_m": 4.01}, "bounds"),
    "linear_time-end-offset-nan": (
        {**_TIME, "offset_end_m": float("nan")},
        "finite|bounds",
    ),
    "linear_time-end-offset-infinite": (
        {**_TIME, "offset_end_m": float("inf")},
        "finite|bounds",
    ),
    "linear_time-no-fit-period": (
        {**_TIME, "fit_start": None, "fit_end": None},
        "range",
    ),
    "linear_time-surveyed-without-surveyor": (
        {**_TIME, **_SURVEYED, "surveyed_by": None},
        "survey",
    ),
    "constant-with-end-offset": ({"offset_end_m": 0.2}, "shape"),
    "linear-with-end-offset": ({**_LINEAR, "offset_end_m": 0.2}, "shape"),
    "constant-surveyed-with-range": (
        {**_SURVEYED, "range_min_m": 1.0, "range_max_m": 2.0},
        "range",
    ),
    "linear-surveyed-without-range": (
        {**_LINEAR, **_SURVEYED, "range_min_m": None, "range_max_m": None},
        "range",
    ),
    "constant-estimated-without-range": (
        {"range_min_m": None, "range_max_m": None},
        "range",
    ),
    "linear-estimated-without-range": (
        {**_LINEAR, "range_min_m": None, "range_max_m": None},
        "range",
    ),
    "estimated-with-survey-fields": ({"surveyed_by": "x"}, "survey"),
    "unknown-method": ({"method": "quadratic"}, "method"),
}


def insert_row(conn: sa.Connection, station: object, **columns: object) -> None:
    values = {
        **_BASE,
        **columns,
        "station_id": station,
        "basis": columns.get("basis", _BASE["basis"]),
        "reason": "r",
        "requested_by": "someone",
    }
    names = ", ".join(values)
    marks = ", ".join(f":{n}" for n in values)
    conn.execute(
        sa.text(
            f"INSERT INTO level_corrections ({names}, created_at) "
            f"VALUES ({marks}, now())"
        ),
        values,
    )


@pytest.fixture
def station(db_connection: sa.Connection) -> object:
    native_pair(db_connection, open_curve=True)
    return db_connection.scalar(sa.text("SELECT id FROM stations LIMIT 1"))


class TestCheckMatrix:
    @pytest.mark.parametrize("name", list(VALID_ROWS))
    def test_a_valid_method_and_basis_combination_inserts(
        self, db_connection: sa.Connection, station: object, name: str
    ) -> None:
        insert_row(db_connection, station, **VALID_ROWS[name])

    @pytest.mark.parametrize("name", list(INVALID_ROWS))
    def test_every_other_combination_is_refused_by_its_check(
        self, db_connection: sa.Connection, station: object, name: str
    ) -> None:
        columns, check = INVALID_ROWS[name]
        with (
            pytest.raises(sa.exc.IntegrityError) as caught,
            db_connection.begin_nested(),
        ):
            insert_row(db_connection, station, **columns)
        assert re.search(f"ck_level_corrections_({check})", str(caught.value))


class TestStoreRoundTrip:
    def test_a_time_linear_record_is_stored_and_read_back(
        self, db_connection: sa.Connection, station: object
    ) -> None:
        record = drift_for(StationId(station), reason="drift")
        repository = PgLevelCorrectionStore(db_connection)
        repository.add(record)
        assert repository.fetch(record.id) == record

    def test_an_old_record_reads_back_with_no_end_offset(
        self, db_connection: sa.Connection, station: object
    ) -> None:
        record = record_for(StationId(station))
        repository = PgLevelCorrectionStore(db_connection)
        repository.add(record)
        fetched = repository.fetch(record.id)
        assert fetched is not None and fetched.offset_end_m is None

    def test_a_time_linear_record_cannot_be_ended_early(
        self, db_connection: sa.Connection, station: object
    ) -> None:
        record = drift_for(StationId(station))
        repository = PgLevelCorrectionStore(db_connection)
        repository.add(record)
        with pytest.raises(ValueError, match="cannot be ended early"):
            repository.end(
                record.id,
                valid_to=START + timedelta(days=1),
                ended_by="op",
                ended_at=_NOW,
                end_reason="wrong",
            )


class TestSqlApplyParity:
    """`level_correction_apply(level, lc, at)` equals the Python seam to 1e-12."""

    @pytest.mark.parametrize(
        ("start", "end"), [(0.1, 0.5), (0.5, 0.1), (-0.3, 0.4), (0.0, 0.0), (1.0, -1.0)]
    )
    def test_matches_python_on_a_grid_of_instants(
        self, db_connection: sa.Connection, start: float, end: float
    ) -> None:
        record = drift_for(
            StationId(uuid4()), offset_m=start, offset_end_m=end, valid_to=END
        )
        frozen = record.freeze(0.0)
        span = END - START
        instants = [
            START,
            START + timedelta(microseconds=1),
            START + span / 3,
            START + span / 2,
            START + timedelta(hours=7, microseconds=3),
            START + timedelta(microseconds=71999863749),
            END - timedelta(microseconds=1),
        ]
        for at in instants:
            for level in (-3.0, 0.0, 0.05, 2.5):
                expected = apply_level_correction(level, at, [frozen]).value_m
                got = db_connection.scalar(
                    sa.text(
                        "SELECT public.level_correction_apply("
                        ":level, CAST(:lc AS jsonb), :at)"
                    ),
                    {"level": level, "lc": json.dumps(frozen.to_evidence()), "at": at},
                )
                assert got == pytest.approx(expected, rel=1e-12, abs=1e-12)

    @pytest.mark.parametrize(
        "at",
        [START - timedelta(microseconds=1), END, END + timedelta(days=1), None],
    )
    def test_outside_the_period_or_without_an_instant_is_a_refusal(
        self, db_connection: sa.Connection, at: datetime | None
    ) -> None:
        key = drift_for(StationId(uuid4())).freeze(0.0).to_evidence()
        got = db_connection.scalar(
            sa.text(
                "SELECT public.level_correction_apply(0.5, CAST(:lc AS jsonb), :at)"
            ),
            {"lc": json.dumps(key), "at": at},
        )
        assert got is None

    @pytest.mark.parametrize(
        "changes",
        [
            {"valid_to": None},
            {"offset_end_m": "0.3"},
            {"offset_m": None},
            {"valid_from": "yesterday"},
        ],
    )
    def test_missing_or_mistyped_fields_give_null(
        self, db_connection: sa.Connection, changes: dict[str, object]
    ) -> None:
        key = {**drift_for(StationId(uuid4())).freeze(0.0).to_evidence(), **changes}
        assert TestApplyFunction.sql(db_connection, 0.5, key) is None

    def test_a_missing_end_offset_gives_null(
        self, db_connection: sa.Connection
    ) -> None:
        key = drift_for(StationId(uuid4())).freeze(0.0).to_evidence()
        del key["offset_end_m"]
        assert TestApplyFunction.sql(db_connection, 0.5, key) is None

    @pytest.mark.parametrize(
        ("start", "end"), [(0.0, 1e-315), (1e-315, 0.0), (0.0, 5e-324), (0.0, 1e-200)]
    )
    def test_a_vanishing_drift_underflows_to_zero_as_in_python(
        self, db_connection: sa.Connection, start: float, end: float
    ) -> None:
        record = drift_for(StationId(uuid4()), offset_m=start, offset_end_m=end)
        frozen = record.freeze(0.0)
        at = START + timedelta(microseconds=1)
        expected = apply_level_correction(0.5, at, [frozen]).value_m
        got = db_connection.scalar(
            sa.text(
                "SELECT public.level_correction_apply(0.5, CAST(:lc AS jsonb), :at)"
            ),
            {"lc": json.dumps(frozen.to_evidence()), "at": at},
        )
        assert got == pytest.approx(expected, abs=1e-12)

    def test_a_small_drift_above_the_underflow_guard_is_kept(
        self, db_connection: sa.Connection
    ) -> None:
        frozen = drift_for(
            StationId(uuid4()), offset_m=0.0, offset_end_m=-1e-101
        ).freeze(0.0)
        at = START + (END - START) / 2
        expected = apply_level_correction(0.0, at, [frozen]).value_m
        assert expected == pytest.approx(-5e-102, rel=1e-12, abs=0)
        got = db_connection.scalar(
            sa.text(
                "SELECT public.level_correction_apply(0.0, CAST(:lc AS jsonb), :at)"
            ),
            {"lc": json.dumps(frozen.to_evidence()), "at": at},
        )
        assert got == pytest.approx(expected, rel=1e-12, abs=0)

    @pytest.mark.parametrize(
        "text",
        [
            "2026-09-27T24:00:00+00:00",
            "2026-09-27T23:60:00+00:00",
            "2026-09-27T23:59:60+00:00",
            "2026-13-01T00:00:00+00:00",
            "2026-04-31T00:00:00+00:00",
            "2026-02-30T00:00:00+00:00",
            "2026-00-10T00:00:00+00:00",
            "0000-01-01T00:00:00+00:00",
        ],
    )
    def test_an_impossible_time_is_refused_not_raised(
        self, db_connection: sa.Connection, text: str
    ) -> None:
        for field in ("valid_from", "valid_to"):
            key = drift_for(StationId(uuid4())).freeze(0.0).to_evidence()
            key[field] = text
            assert TestApplyFunction.sql(db_connection, 0.5, key) is None
        with pytest.raises(ValueError):
            datetime.fromisoformat(text)

    @pytest.mark.parametrize("offset", [-4.0, -3.1, -1.25, 1.0, 3.1, 4.0])
    @pytest.mark.parametrize("level", [-3.0, 0.05, 2.5])
    def test_constant_matches_python_up_to_the_record_limit(
        self, db_connection: sa.Connection, offset: float, level: float
    ) -> None:
        frozen = record_for(StationId(uuid4()), offset_m=offset).freeze(0.0)
        expected = apply_level_correction(level, _NOW, [frozen]).value_m
        assert expected == pytest.approx(level + offset)
        got = TestApplyFunction.sql(db_connection, level, frozen.to_evidence())
        assert got == pytest.approx(expected, rel=1e-9, abs=1e-9)

    @pytest.mark.parametrize("offset", [-3.1, 1.0, 4.0])
    @pytest.mark.parametrize("slope", [0.2, 0.13, -0.2])
    @pytest.mark.parametrize("level", [-90.0, 0.07, 50.0])
    def test_linear_matches_python_including_the_clamp_at_four(
        self, db_connection: sa.Connection, offset: float, slope: float, level: float
    ) -> None:
        frozen = record_for(
            StationId(uuid4()),
            method="linear",
            offset_m=offset,
            slope=slope,
            pivot_stage_m=0.04,
            range_min_m=-100.0,
            range_max_m=100.0,
        ).freeze(0.0)
        expected = apply_level_correction(level, _NOW, [frozen]).value_m
        got = TestApplyFunction.sql(db_connection, level, frozen.to_evidence())
        assert got == pytest.approx(expected, rel=1e-9, abs=1e-9)

    def test_a_slope_that_exceeds_four_metres_is_clamped_to_four(
        self, db_connection: sa.Connection
    ) -> None:
        frozen = record_for(
            StationId(uuid4()),
            method="linear",
            offset_m=1.0,
            slope=0.2,
            pivot_stage_m=0.0,
            range_min_m=-100.0,
            range_max_m=100.0,
        ).freeze(0.0)
        assert TestApplyFunction.sql(
            db_connection, 50.0, frozen.to_evidence()
        ) == pytest.approx(54.0)
        assert apply_level_correction(50.0, _NOW, [frozen]).value_m == pytest.approx(
            54.0
        )

    @pytest.mark.parametrize(
        ("start", "end"), [(-3.1, 3.1), (4.0, -4.0), (-3.1, -3.1), (0.5, 3.1)]
    )
    @pytest.mark.parametrize("fraction", [0.0, 0.5, 0.999999])
    def test_linear_time_matches_python_at_start_middle_and_end(
        self, db_connection: sa.Connection, start: float, end: float, fraction: float
    ) -> None:
        frozen = drift_for(
            StationId(uuid4()), offset_m=start, offset_end_m=end, valid_to=END
        ).freeze(0.0)
        at = START + (END - START) * fraction
        expected = apply_level_correction(0.5, at, [frozen]).value_m
        got = db_connection.scalar(
            sa.text(
                "SELECT public.level_correction_apply(0.5, CAST(:lc AS jsonb), :at)"
            ),
            {"lc": json.dumps(frozen.to_evidence()), "at": at},
        )
        assert got == pytest.approx(expected, rel=1e-9, abs=1e-9)

    def test_a_drift_beyond_the_limit_is_clamped_in_both(
        self, db_connection: sa.Connection
    ) -> None:
        key = drift_for(StationId(uuid4())).freeze(0.0).to_evidence()
        key["offset_m"], key["offset_end_m"] = -50.0, -50.0
        assert TestApplyFunction.sql(db_connection, 0.5, key) == pytest.approx(-3.5)

    def test_the_clamp_holds_in_sql(self, db_connection: sa.Connection) -> None:
        key = drift_for(StationId(uuid4())).freeze(0.0).to_evidence()
        key["offset_end_m"] = 50.0
        key["offset_m"] = 50.0
        assert TestApplyFunction.sql(db_connection, 0.5, key) == pytest.approx(4.5)

    def test_constant_and_linear_values_are_bit_identical_to_the_old_formula(
        self, db_connection: sa.Connection
    ) -> None:
        constant = record_for(StationId(uuid4())).freeze(0.0).to_evidence()
        linear = (
            record_for(
                StationId(uuid4()),
                method="linear",
                offset_m=0.05,
                slope=0.13,
                pivot_stage_m=0.04,
            )
            .freeze(0.0)
            .to_evidence()
        )
        assert TestApplyFunction.sql(db_connection, 0.07, constant) == 0.07 + 0.2
        distance = 0.07 - 0.04
        assert TestApplyFunction.sql(db_connection, 0.07, linear) == 0.07 + max(
            -4.0, min(4.0, 0.05 + 0.13 * distance)
        )


class TestValidationParity:
    """The stored-row validation agrees with `from_evidence` on the same documents."""

    def accepted(self, conn: sa.Connection, hook: Any) -> bool:
        try:
            with conn.begin_nested():
                native_pair(
                    conn,
                    level=RAW_IN_RANGE,
                    correction=lambda sid: drift_for(sid),
                    open_curve=True,
                    evidence_hook=hook,
                )
        except sa.exc.DBAPIError as error:
            assert "invalid level correction" in str(error)
            return False
        return True

    def test_a_well_formed_twelve_field_key_is_accepted(
        self, db_connection: sa.Connection
    ) -> None:
        assert self.accepted(db_connection, lambda d: d)

    @pytest.mark.parametrize(
        "changes",
        [
            {"offset_end_m": None},
            {"offset_end_m": "0.3"},
            {"offset_end_m": 4.01},
            {"valid_to": None},
            {"slope": 0.1},
            {"pivot_stage_m": 0.05},
            {"range_min_m": 0.0, "range_max_m": 0.1},
            {"method": "constant"},
            {"method": "cubic"},
        ],
    )
    def test_malformed_time_linear_keys_are_refused_as_from_evidence_refuses(
        self, db_connection: sa.Connection, changes: dict[str, object]
    ) -> None:
        document = {
            **drift_for(StationId(uuid4())).freeze(0.0).to_evidence(),
            **changes,
        }
        python_accepts = True
        try:
            FrozenLevelCorrection.from_evidence(document)
        except ValueError:
            python_accepts = False
        sql_accepts = self.accepted(db_connection, lambda d: self._with(d, changes))
        assert python_accepts is False
        assert sql_accepts is False

    @pytest.mark.parametrize(
        "text",
        ["2026-10-05T24:00:00+00:00", "2026-13-01T00:00:00+00:00"],
    )
    def test_a_time_python_rejects_is_refused_by_the_stored_row_check(
        self, db_connection: sa.Connection, text: str
    ) -> None:
        changes = {"valid_to": text}
        document = {
            **drift_for(StationId(uuid4())).freeze(0.0).to_evidence(),
            **changes,
        }
        with pytest.raises(ValueError):
            FrozenLevelCorrection.from_evidence(document)
        assert not self.accepted(db_connection, lambda d: self._with(d, changes))

    @pytest.mark.parametrize(
        "changes",
        [
            {"valid_to": "2026-09-27T00:00:00+00:00"},
            {"valid_from": "2026-10-01T00:00:00+00:00"},
        ],
    )
    def test_an_instant_outside_the_period_is_refused(
        self, db_connection: sa.Connection, changes: dict[str, object]
    ) -> None:
        document = {
            **drift_for(StationId(uuid4())).freeze(0.0).to_evidence(),
            **changes,
        }
        assert not FrozenLevelCorrection.from_evidence(document).covers(_NOW)
        assert not self.accepted(db_connection, lambda d: self._with(d, changes))

    @staticmethod
    def _with(data: dict[str, Any], changes: dict[str, object]) -> dict[str, Any]:
        data["level_correction"].update(changes)
        return data

    def test_eleven_fields_with_method_time_linear_are_refused(
        self, db_connection: sa.Connection
    ) -> None:
        def hook(d: dict[str, Any]) -> dict[str, Any]:
            del d["level_correction"]["offset_end_m"]
            return d

        assert not self.accepted(db_connection, hook)

    def test_twelve_fields_for_a_constant_are_refused(
        self, db_connection: sa.Connection
    ) -> None:
        def hook(d: dict[str, Any]) -> dict[str, Any]:
            d["level_correction"].update(method="constant", offset_end_m=0.1)
            return d

        assert not self.accepted(db_connection, hook)

    def test_an_extra_key_in_place_of_the_end_offset_is_refused(
        self, db_connection: sa.Connection
    ) -> None:
        def hook(d: dict[str, Any]) -> dict[str, Any]:
            del d["level_correction"]["offset_end_m"]
            d["level_correction"]["extra"] = 0.1
            return d

        assert not self.accepted(db_connection, hook)

    def test_a_duplicate_end_offset_in_the_raw_text_is_refused(
        self, db_connection: sa.Connection
    ) -> None:
        from tests.integration.store.test_forecast_rating_history import _v2_parent

        _, row = _v2_parent(db_connection, open_curve=True)
        data = json.loads(row["content"])
        data["level_correction"] = (
            drift_for(row["station_id"], valid_from=START, valid_to=END)
            .freeze(0.0)
            .to_evidence()
        )
        text = canonical_content(data)
        found = '"offset_end_m":0.5'
        assert found in text
        text = text.replace(found, f"{found},{found}", 1)
        variant = {**row, "content": text, "fingerprint": content_digest(text)}
        with (
            pytest.raises(sa.exc.DBAPIError, match="invalid level correction"),
            db_connection.begin_nested(),
        ):
            db_connection.execute(sa.insert(rating_derived_discharge).values(**variant))


class TestProtectedCallersRecomputeTheCorrectedLevel:
    def test_history_readers_apply_the_drift_at_the_sample_instant(
        self, db_connection: sa.Connection
    ) -> None:
        # Raw 0.05 m; the drifted offset (about 0.22 m) lifts it above the curve.
        _, parent = native_pair(
            db_connection,
            level=RAW_IN_RANGE,
            correction=lambda sid: drift_for(sid),
            open_curve=True,
        )
        store(db_connection, parent)
        sample = forecast_history(db_connection, parent)["samples"][0]
        assert sample["discharge"] == pytest.approx(
            2.0 + (RAW_IN_RANGE + EXPECTED_OFFSET) * 10, abs=1e-9
        )
        assert "extrapolated_above" in sample["warnings"]
        assert station_history(db_connection)["samples"][0]["value"] == pytest.approx(
            sample["discharge"]
        )

    def test_the_drift_is_taken_at_the_observation_not_the_forecast_instant(
        self, db_connection: sa.Connection
    ) -> None:
        """Offset 0.05 m at the observation (10% into the period), 0.10 m at the
        forecast issue time one day later. Raw 0.02 m is inside the curve
        (0.0 to 0.1 m) at the first and above it at the second."""
        _, parent = native_pair(
            db_connection,
            level=0.02,
            correction=lambda sid: drift_for(
                sid,
                offset_m=0.0,
                offset_end_m=0.5,
                valid_from=_NOW - timedelta(days=1),
                valid_to=_NOW + timedelta(days=9),
            ),
            open_curve=True,
        )
        store(db_connection, parent)
        sample = forecast_history(db_connection, parent)["samples"][0]
        assert sample["discharge"] == pytest.approx(2.0 + 0.07 * 10, abs=1e-9)
        assert not any(w.startswith("extrapolated") for w in sample["warnings"])

    def test_a_tampered_end_offset_changes_the_extrapolation_check(
        self, db_connection: sa.Connection
    ) -> None:
        # Evidence claims the offset ended at -0.5: the reader's recomputed level
        # lies inside the curve, so the stored extrapolation flag no longer fits.
        _, parent = native_pair(
            db_connection,
            level=RAW_IN_RANGE,
            correction=lambda sid: drift_for(sid),
            open_curve=True,
            evidence_hook=mutate(offset_end_m=-0.5),
        )
        store(db_connection, parent)
        with pytest.raises(sa.exc.DBAPIError, match="rating history extrapolation"):
            forecast_history(db_connection, parent)

    @pytest.mark.parametrize(
        ("value", "tampered_end"),
        [(0.95, 0.0), (1.85, 1.0)],
        ids=["below-the-curve", "above-the-curve"],
    )
    def test_the_provisional_trigger_range_checks_the_drifted_level(
        self, db_connection: sa.Connection, value: float, tampered_end: float
    ) -> None:
        """The observation sits 20% into the period, where the drift is 0.10 m: raw
        0.95 m (below the curve at 1.0 m) and 1.85 m (inside, up to 2.0 m) end up
        inside. Evidence claiming another end offset puts the recomputed level just
        outside either endpoint and the trigger refuses it."""
        obs, curve, feed, proof = seed(
            db_connection, observed_at=BEFORE_EXPIRY, value=value
        )
        permit_fixture(db_connection, feed.tenant_id)
        record = fixed_correction(
            curve,
            method="linear_time",
            offset_m=0.0,
            offset_end_m=0.5,
            range_min_m=None,
            range_max_m=None,
            valid_from=ensure_utc(BEFORE_EXPIRY - timedelta(days=2)),
            valid_to=ensure_utc(BEFORE_EXPIRY + timedelta(days=8)),
        )
        corrected = convert_provisional_discharge(
            observation=obs,
            curves=[curve],
            feed_evidence=feed,
            reference_proof=proof,
            at=PROVISIONAL_NOW,
            correction=record,
        )
        assert corrected.discharge == pytest.approx(10.0 + (value + 0.1 - 1.0) * 10)
        PgProvisionalDischargeStore(db_connection).store_provisional_discharge(
            corrected, captured_at=PROVISIONAL_NOW, correction=record
        )
        document = json.loads(corrected.content)
        document["level_correction"]["offset_end_m"] = tampered_end
        content = canonical_content(document)
        values = raw_values(corrected) | {
            "content": content,
            "fingerprint": content_digest(content),
        }
        with (
            pytest.raises(sa.exc.DBAPIError, match="reference disagreement"),
            db_connection.begin_nested(),
        ):
            db_connection.execute(
                sa.insert(provisional_discharges).values(
                    **values, captured_at=PROVISIONAL_NOW
                )
            )
