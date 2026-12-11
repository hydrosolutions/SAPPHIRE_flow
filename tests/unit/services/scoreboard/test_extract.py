from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import polars as pl

from sapphire_flow.services.forecast_lab.bafu_archive import (
    BafuArchiveRun,
    BafuEnvelopePoint,
    BafuRunUnavailable,
)
from sapphire_flow.services.scoreboard import extract
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import EnsembleRepresentation, QcStatus

if TYPE_CHECKING:
    import pytest

T0 = ensure_utc(datetime(2026, 8, 1, 3, tzinfo=UTC))


def _run(code: str, issued: datetime) -> BafuArchiveRun:
    points = tuple(
        BafuEnvelopePoint(
            valid_time=ensure_utc(issued + timedelta(hours=i)),
            minimum=1.0 + i,
            p25=2.0 + i,
            median=3.0 + i,
            p75=4.0 + i,
            maximum=5.0 + i,
        )
        for i in range(3)
    )
    return BafuArchiveRun(
        station_code=code,
        run_id="r",
        issued_at=ensure_utc(issued),
        inventory_produced_at=ensure_utc(issued),
        unit="m3/s",
        native_step_seconds=3600,
        horizon_start=points[0].valid_time,
        horizon_end=points[-1].valid_time,
        points=points,
        quality_flags=(),
    )


class TestExtractBafu:
    def test_every_run_in_window_becomes_rows_and_unreadable_runs_are_counted(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        issued = [T0, T0 + timedelta(hours=6), T0 + timedelta(days=30)]
        monkeypatch.setattr(extract, "list_run_issued_ats", lambda _b, _c: issued)

        def fake_read(_b: Path, code: str, *, issued_at: datetime) -> object:
            if issued_at == issued[1]:
                return BafuRunUnavailable(reason="unreadable_archive_file")
            return _run(code, issued_at)

        monkeypatch.setattr(extract, "read_bafu_run", fake_read)
        out = extract.extract_bafu(
            Path("."), ["2009"], start=T0, end=ensure_utc(T0 + timedelta(days=1))
        )
        assert (out.runs_read, out.runs_unavailable) == (1, 1)
        assert out.table.height == 3
        row = out.table.sort("valid_time_utc").row(0, named=True)
        assert (row["source"], row["q25"], row["q50"], row["q75"]) == (
            "bafu",
            2.0,
            3.0,
            4.0,
        )
        assert row["lead_hours"] == 0.0

    def test_nothing_in_window_gives_an_empty_table(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(extract, "list_run_issued_ats", lambda _b, _c: [])
        out = extract.extract_bafu(Path("."), ["2009"], start=T0, end=T0)
        assert out.table.is_empty()


class TestObservationsToReadings:
    def test_failed_and_missing_are_dropped_suspect_and_unchecked_kept(self) -> None:
        def obs(status: QcStatus, value: float | None) -> SimpleNamespace:
            return SimpleNamespace(
                station_id="s1", timestamp=T0, value=value, qc_status=status
            )

        rows = [
            obs(QcStatus.QC_PASSED, 1.0),
            obs(QcStatus.QC_SUSPECT, 2.0),
            obs(QcStatus.QC_UNCHECKED, 3.0),
            obs(QcStatus.QC_FAILED, 4.0),
            obs(QcStatus.QC_PASSED, None),
        ]
        out = extract.observations_to_readings(rows, {"s1": "2009"})  # type: ignore[arg-type]
        assert out["value"].to_list() == [1.0, 2.0, 3.0]
        assert out["station_code"].unique().to_list() == ["2009"]


def _forecast(
    values: pl.DataFrame, representation: EnsembleRepresentation
) -> SimpleNamespace:
    return SimpleNamespace(
        station_id="s1",
        model_id="m1",
        issued_at=T0,
        representation=representation,
        ensemble=SimpleNamespace(values=values),
    )


class TestSap3ToLong:
    def test_members_reduce_to_empirical_quantiles(self) -> None:
        values = pl.DataFrame(
            {
                "valid_time": [ensure_utc(T0 + timedelta(hours=1))] * 5,
                "member_id": [0, 1, 2, 3, 4],
                "value": [1.0, 2.0, 3.0, 4.0, 5.0],
            }
        ).with_columns(pl.col("valid_time").cast(pl.Datetime("us", "UTC")))
        out = extract.sap3_forecasts_to_long(
            [_forecast(values, EnsembleRepresentation.MEMBERS)],
            {"s1": "2009"},  # type: ignore[list-item,arg-type]
        )
        row = out.row(0, named=True)
        assert (row["q25"], row["q50"], row["q75"]) == (2.0, 3.0, 4.0)
        assert (row["q_min"], row["q_max"]) == (1.0, 5.0)
        assert (row["source"], row["model"], row["station_code"]) == (
            "sap3",
            "m1",
            "2009",
        )
        assert row["lead_hours"] == 1.0

    def test_quantile_forecast_picks_nearest_published_levels(self) -> None:
        levels = [0.05, 0.2, 0.5, 0.8, 0.95]
        values = pl.DataFrame(
            {
                "valid_time": [ensure_utc(T0 + timedelta(hours=1))] * 5,
                "quantile": levels,
                "value": [10.0, 20.0, 50.0, 80.0, 95.0],
            }
        ).with_columns(pl.col("valid_time").cast(pl.Datetime("us", "UTC")))
        out = extract.sap3_forecasts_to_long(
            [_forecast(values, EnsembleRepresentation.QUANTILES)],
            {"s1": "2009"},  # type: ignore[list-item,arg-type]
        )
        row = out.row(0, named=True)
        assert (row["q25"], row["q50"], row["q75"]) == (20.0, 50.0, 80.0)

    def test_no_forecasts_gives_an_empty_table(self) -> None:
        assert extract.sap3_forecasts_to_long([], {}).is_empty()


class TestBafuWindowMargin:
    def test_run_issued_just_before_start_is_kept_for_pairing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        issued = [T0 - timedelta(hours=2), T0 - timedelta(hours=7)]
        monkeypatch.setattr(extract, "list_run_issued_ats", lambda _b, _c: issued)
        monkeypatch.setattr(
            extract,
            "read_bafu_run",
            lambda _b, code, *, issued_at: _run(code, issued_at),
        )
        out = extract.extract_bafu(
            Path("."), ["2009"], start=T0, end=T0 + timedelta(days=1)
        )
        assert out.runs_read == 1
