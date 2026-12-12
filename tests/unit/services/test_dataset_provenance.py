from __future__ import annotations

import dataclasses
import json
import random
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING
from uuid import uuid4

import polars as pl
import pytest

from sapphire_flow.services.dataset_provenance import (
    build_target_provenance,
    expand_periods,
    provenance_periods,
    sidecar_path,
    sidecar_payload,
    write_training_sidecar,
)
from sapphire_flow.services.training import train_group_model, train_station_model
from sapphire_flow.services.training_data import (
    _observations_to_dataframe,  # pyright: ignore[reportPrivateUsage]
    assemble_group_training_data,
    assemble_station_training_data,
    floor_to_time_step,
    resample_to_time_step,
)
from sapphire_flow.types.dataset_provenance import (
    DEFAULT_DELIVERED_LABEL,
    classify_value_source,
    display_label,
)
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import ObservationSource
from sapphire_flow.types.ids import (
    ArtifactId,
    RatingCurveId,
    StationGroupId,
    StationId,
)
from sapphire_flow.types.station import StationGroup
from tests.conftest import make_observation, make_station_config
from tests.fakes.fake_adapters import FakeWeatherReanalysisSource
from tests.fakes.fake_models import FakeGroupForecastModel, FakeStationForecastModel
from tests.fakes.fake_stores import (
    FakeBasinStore,
    FakeObservationStore,
    FakeStationStore,
)
from tests.unit.services.test_training_data import (
    _make_forcing,  # pyright: ignore[reportPrivateUsage]
    _weather_source,  # pyright: ignore[reportPrivateUsage]
)

if TYPE_CHECKING:
    from pathlib import Path

_START = ensure_utc(datetime(2020, 1, 1, tzinfo=UTC))
_END = ensure_utc(datetime(2020, 6, 1, tzinfo=UTC))
_HOUR = timedelta(hours=1)
_DAY = timedelta(days=1)


def _obs(
    sid: StationId,
    hour: int,
    source: ObservationSource = ObservationSource.MEASURED,
    *,
    delivery_id: str | None = None,
    curve_id: RatingCurveId | None = None,
):
    base = make_observation(
        station_id=sid,
        value=float(hour) + 1.0,
        timestamp=ensure_utc(_START + timedelta(hours=hour)),
        rng=random.Random(uuid4().int),
    )
    return replace(
        base, source=source, delivery_id=delivery_id, rating_curve_id=curve_id
    )


class _CurveStore:
    def __init__(self, versions: dict[RatingCurveId, int]) -> None:
        self.versions = versions
        self.calls: list[RatingCurveId] = []

    def fetch_curve_by_id(self, station_id, curve_id, *, include_dated=False):
        self.calls.append(curve_id)
        version = self.versions.get(curve_id)
        return None if version is None else SimpleNamespace(version=version)


def _build(obs, step, store=None, sid=None):
    sid = sid or obs[0].station_id
    frame = resample_to_time_step(_observations_to_dataframe(obs, "discharge"), step)
    return build_target_provenance(
        station_id=sid,
        observations=obs,
        target_timestamps=frame["timestamp"].to_list(),
        bucket_of=lambda ts: floor_to_time_step(ts, step),
        rating_curve_store=store,
    ), frame


class TestMappingTable:
    @pytest.mark.parametrize(
        ("source", "delivery_id", "expected"),
        [
            (ObservationSource.RATING_CURVE_DERIVED, None, "calculated_from_level"),
            (ObservationSource.RATING_CURVE_DERIVED, "d1", "calculated_from_level"),
            (ObservationSource.MANUAL_IMPORT, "d1", "delivered"),
            (ObservationSource.MANUAL_IMPORT, None, "manual_import"),
            (ObservationSource.MEASURED, "d1", "measured_feed"),
            (ObservationSource.MEASURED, None, "measured_feed"),
            (ObservationSource.COMPONENT_DERIVED, None, "component_derived"),
        ],
    )
    def test_each_row(self, source, delivery_id, expected) -> None:
        assert classify_value_source(source, delivery_id) == expected

    def test_label_uses_configured_provider_else_default(self) -> None:
        assert display_label("delivered", "CHWRR") == "CHWRR"
        assert display_label("delivered", None) == DEFAULT_DELIVERED_LABEL
        assert display_label("measured_feed", "CHWRR") == "measured feed"


class TestBuildTargetProvenance:
    def test_one_row_per_target_row_same_order(self) -> None:
        sid = StationId(uuid4())
        obs = [_obs(sid, h) for h in (5, 1, 3)]
        prov, frame = _build(obs, _HOUR)
        assert prov["timestamp"].to_list() == frame["timestamp"].to_list()
        assert set(prov["value_source"]) == {"measured_feed"}
        assert prov["correction_version"].null_count() == prov.height

    def test_mixed_step_lists_sources(self) -> None:
        sid = StationId(uuid4())
        obs = [
            _obs(sid, 1, ObservationSource.MANUAL_IMPORT, delivery_id="d-1"),
            _obs(sid, 2, ObservationSource.RATING_CURVE_DERIVED),
            _obs(sid, 30),
        ]
        prov, frame = _build(obs, _DAY)
        assert prov["timestamp"].to_list() == frame["timestamp"].to_list()
        first, second = prov.to_dicts()
        assert first["value_source"] == "mixed"
        assert first["sources"] == "calculated_from_level,delivered"
        assert first["delivery_id"] == "d-1"
        assert second["value_source"] == "measured_feed"

    def test_curve_version_fetched_once_per_distinct_curve(self) -> None:
        sid = StationId(uuid4())
        c1, c2 = RatingCurveId(uuid4()), RatingCurveId(uuid4())
        obs = [
            _obs(sid, h, ObservationSource.RATING_CURVE_DERIVED, curve_id=c)
            for h, c in ((0, c1), (1, c1), (2, c2))
        ]
        store = _CurveStore({c1: 3, c2: 7})
        prov, _ = _build(obs, _HOUR, store)
        assert sorted(store.calls, key=str) == sorted([c1, c2], key=str)
        assert prov["rating_curve_version"].to_list() == ["3", "3", "7"]
        assert prov["rating_curve_id"].to_list() == [str(c1), str(c1), str(c2)]

    def test_missing_curve_gives_null_version(self) -> None:
        sid = StationId(uuid4())
        curve = RatingCurveId(uuid4())
        obs = [_obs(sid, 0, ObservationSource.RATING_CURVE_DERIVED, curve_id=curve)]
        prov, _ = _build(obs, _HOUR, _CurveStore({}))
        row = prov.to_dicts()[0]
        assert row["rating_curve_version"] is None
        assert row["rating_curve_id"] == str(curve)


def _seed(sid, station_store, obs_store, forcing, obs):
    station_store.store_station(make_station_config(station_id=sid))
    station_store.store_weather_source(_weather_source(sid))
    obs_store.store_observations(obs)
    forcing.extend(_make_forcing(sid))


def _assemble(sid, obs, curve_store=None):
    station_store, obs_store, forcing = FakeStationStore(), FakeObservationStore(), []
    _seed(sid, station_store, obs_store, forcing, obs)
    return assemble_station_training_data(
        station_id=sid,
        model=FakeStationForecastModel(),
        period_start=_START,
        period_end=_END,
        time_step=_HOUR,
        forcing_source=FakeWeatherReanalysisSource(forcing),
        obs_store=obs_store,
        basin_store=FakeBasinStore(),
        station_store=station_store,
        rating_curve_store=curve_store,
    )


class TestAssembleCarriesProvenance:
    def test_frame_aligned_with_past_targets(self) -> None:
        sid = StationId(uuid4())
        obs = [
            _obs(sid, h, ObservationSource.MANUAL_IMPORT, delivery_id="d")
            for h in range(4)
        ]
        data = _assemble(sid, obs)
        assert data is not None and data.target_provenance is not None
        assert (
            data.target_provenance["timestamp"].to_list()
            == data.past_targets["timestamp"].to_list()
        )
        assert set(data.target_provenance["value_source"]) == {"delivered"}

    def test_model_frames_and_artifact_bytes_unchanged_by_provenance(self) -> None:
        sid = StationId(uuid4())
        obs = [
            _obs(sid, h, ObservationSource.MANUAL_IMPORT, delivery_id="d")
            for h in range(6)
        ]
        with_prov = _assemble(sid, obs)
        assert with_prov is not None
        without = replace(with_prov, target_provenance=None)
        expected = resample_to_time_step(
            _observations_to_dataframe(obs, "discharge"), _HOUR
        )
        assert with_prov.past_targets.equals(expected)
        assert list(with_prov.past_targets.columns) == ["timestamp", "discharge"]
        model = FakeStationForecastModel()
        bytes_a = train_station_model(model, with_prov, {}, random.Random(7))
        bytes_b = train_station_model(model, without, {}, random.Random(7))
        assert bytes_a == bytes_b
        assert {f.name for f in dataclasses.fields(with_prov)} >= {"target_provenance"}


class _ArtifactStore:
    def __init__(self, path: Path | None) -> None:
        self.path = path

    def fetch_artifact_record(self, artifact_id):
        if self.path is None:
            raise OSError("store down")
        return SimpleNamespace(artifact_path=str(self.path))


class TestSidecar:
    def test_station_sidecar_has_hash_counts_and_provider(self, tmp_path: Path) -> None:
        sid = StationId(uuid4())
        obs = [
            _obs(sid, h, ObservationSource.MANUAL_IMPORT, delivery_id="d")
            for h in range(3)
        ]
        data = _assemble(sid, obs)
        art = tmp_path / "a.bin"
        written = write_training_sidecar(
            _ArtifactStore(art), ArtifactId(uuid4()), data, sid, "CHWRR"
        )
        assert written == sidecar_path(art) == tmp_path / "a.provenance.json"
        payload = json.loads(written.read_text())
        assert payload["delivered_data_provider"] == "CHWRR"
        station = payload["stations"][str(sid)]
        assert station["counts"] == {"delivered": 3}
        assert len(station["sha256"]) == 64
        assert len(station["periods"]) == 1
        assert station["periods"][0]["value_source"] == "delivered"

    def test_hash_stable_on_rerun(self, tmp_path: Path) -> None:
        sid = StationId(uuid4())
        obs = [_obs(sid, h) for h in range(3)]
        hashes = []
        for name in ("a", "b"):
            data = _assemble(sid, obs)
            path = write_training_sidecar(
                _ArtifactStore(tmp_path / f"{name}.bin"),
                ArtifactId(uuid4()),
                data,
                sid,
                None,
            )
            assert path is not None
            hashes.append(json.loads(path.read_text())["stations"][str(sid)]["sha256"])
        assert hashes[0] == hashes[1]

    def test_failure_is_swallowed(self, tmp_path: Path) -> None:
        sid = StationId(uuid4())
        data = _assemble(sid, [_obs(sid, 0)])
        assert (
            write_training_sidecar(
                _ArtifactStore(None), ArtifactId(uuid4()), data, sid, None
            )
            is None
        )

    def test_group_sidecar_keyed_per_station(self, tmp_path: Path) -> None:
        s1, s2 = StationId(uuid4()), StationId(uuid4())
        station_store, obs_store, forcing = (
            FakeStationStore(),
            FakeObservationStore(),
            [],
        )
        _seed(s1, station_store, obs_store, forcing, [_obs(s1, h) for h in range(3)])
        _seed(
            s2,
            station_store,
            obs_store,
            forcing,
            [
                _obs(s2, h, ObservationSource.MANUAL_IMPORT, delivery_id="d")
                for h in range(2)
            ],
        )
        group = StationGroup(
            id=StationGroupId(uuid4()),
            name="g",
            station_ids=frozenset({s1, s2}),
            created_at=_START,
        )
        data = assemble_group_training_data(
            group=group,
            model=FakeGroupForecastModel(),
            period_start=_START,
            period_end=_END,
            time_step=_HOUR,
            forcing_source=FakeWeatherReanalysisSource(forcing),
            obs_store=obs_store,
            basin_store=FakeBasinStore(),
            station_store=station_store,
        )
        assert data is not None
        path = write_training_sidecar(
            _ArtifactStore(tmp_path / "g.bin"), ArtifactId(uuid4()), data, None, None
        )
        assert path is not None
        stations = json.loads(path.read_text())["stations"]
        assert stations[str(s1)]["counts"] == {"measured_feed": 3}
        assert stations[str(s2)]["counts"] == {"delivered": 2}
        group_bytes = train_group_model(
            FakeGroupForecastModel(), data, {}, random.Random(3)
        )
        stripped = replace(data, target_provenance=None)
        assert group_bytes == train_group_model(
            FakeGroupForecastModel(), stripped, {}, random.Random(3)
        )


class _RaisingCurveStore:
    def fetch_curve_by_id(self, station_id, curve_id, *, include_dated=False):
        raise RuntimeError("curve store down")


class TestProvenanceNeverFailsTraining:
    def test_raising_curve_store_leaves_model_inputs_unchanged(self) -> None:
        sid = StationId(uuid4())
        curve = RatingCurveId(uuid4())
        obs = [
            _obs(sid, h, ObservationSource.RATING_CURVE_DERIVED, curve_id=curve)
            for h in range(6)
        ]
        baseline = _assemble(sid, obs, None)
        failing = _assemble(sid, obs, _RaisingCurveStore())
        assert baseline is not None and failing is not None
        assert failing.target_provenance is None
        assert baseline.target_provenance is not None
        for name in ("past_targets", "past_dynamic", "future_dynamic"):
            assert getattr(failing, name).equals(getattr(baseline, name))
        assert failing.static == baseline.static or failing.static.equals(
            baseline.static
        )
        model = FakeStationForecastModel()
        assert train_station_model(
            model, failing, {}, random.Random(1)
        ) == train_station_model(model, baseline, {}, random.Random(1))

    def test_sidecar_failure_leaves_artifact_intact(self, tmp_path: Path) -> None:
        sid = StationId(uuid4())
        data = _assemble(sid, [_obs(sid, 0)])
        artifact = tmp_path / "a.bin"
        artifact.write_bytes(b"model-bytes")
        missing_dir = tmp_path / "gone" / "a.bin"
        assert (
            write_training_sidecar(
                _ArtifactStore(missing_dir), ArtifactId(uuid4()), data, sid, None
            )
            is None
        )
        assert artifact.read_bytes() == b"model-bytes"
        ok = write_training_sidecar(
            _ArtifactStore(artifact), ArtifactId(uuid4()), data, sid, None
        )
        assert ok == tmp_path / "a.provenance.json" and ok.exists()
        assert artifact.read_bytes() == b"model-bytes"


def _frame(rows: list[tuple[int, str]], step: timedelta = _DAY) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "timestamp": [_START + step * i for i, _ in rows],
            "value_source": [v for _, v in rows],
            "delivery_id": [None] * len(rows),
            "sources": [v for _, v in rows],
            "rating_curve_id": [None] * len(rows),
            "rating_curve_version": [None] * len(rows),
            "correction_version": [None] * len(rows),
        },
        schema={
            "timestamp": pl.Datetime("us", "UTC"),
            **{
                c: pl.Utf8
                for c in (
                    "value_source",
                    "delivery_id",
                    "sources",
                    "rating_curve_id",
                    "rating_curve_version",
                    "correction_version",
                )
            },
        },
    )


class TestPeriods:
    def test_round_trip_expands_to_original_frame(self) -> None:
        frame = _frame([(0, "a"), (1, "a"), (2, "b"), (4, "b"), (5, "a")])
        periods = provenance_periods(frame, _DAY)
        assert expand_periods(periods, _DAY).equals(frame)

    def test_ten_year_daily_series_is_a_few_periods(self) -> None:
        n = 3650
        frame = _frame(
            [(i, "delivered" if i < 2000 else "measured_feed") for i in range(n)]
        )
        periods = provenance_periods(frame, _DAY)
        assert periods.height == 2
        assert periods["end"][0] == _START + _DAY * 1999

    def test_gap_splits_a_period(self) -> None:
        periods = provenance_periods(_frame([(0, "a"), (1, "a"), (3, "a")]), _DAY)
        assert periods.height == 2

    def test_source_change_splits_a_period(self) -> None:
        periods = provenance_periods(_frame([(0, "a"), (1, "b"), (2, "b")]), _DAY)
        assert periods["value_source"].to_list() == ["a", "b"]
        assert periods["start"][1] == _START + _DAY

    def test_hash_stable_and_counts_kept(self) -> None:
        sid = StationId(uuid4())
        frame = _frame([(0, "a"), (1, "a"), (2, "b")])
        first = sidecar_payload({sid: frame}, None, _DAY)
        second = sidecar_payload({sid: frame}, None, _DAY)
        assert first == second
        station = first["stations"][str(sid)]  # type: ignore[index]
        assert station["counts"] == {"a": 2, "b": 1}
        assert first["schema_version"] == 2
