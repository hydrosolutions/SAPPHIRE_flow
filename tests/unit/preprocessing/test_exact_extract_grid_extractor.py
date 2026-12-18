from __future__ import annotations

import math
import uuid
from datetime import UTC, datetime
from typing import Any

import geopandas as gpd
import numpy as np
import polars as pl
import pytest
import rioxarray  # type: ignore[import-untyped]  # noqa: F401
import xarray as xr
from exactextract import exact_extract  # type: ignore[import-untyped]
from polars.testing import assert_frame_equal
from shapely.geometry import box

from sapphire_flow.exceptions import ExtractionError
from sapphire_flow.preprocessing import exact_extract_grid_extractor as module
from sapphire_flow.preprocessing.exact_extract_grid_extractor import (
    ExactExtractGridExtractor,
    _to_utc_datetime,
)
from sapphire_flow.protocols.grid_extractor import GridExtractor
from sapphire_flow.types.basin import Basin
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.enums import (
    SpatialRepresentation,
    WeatherSourceRole,
    WeatherSourceStatus,
)
from sapphire_flow.types.ids import BasinId, StationId
from sapphire_flow.types.station import StationWeatherSource
from sapphire_flow.types.weather import BasinAverageForecast


def _make_grid(
    *,
    n_members: int = 3,
    n_times: int = 2,
    n_lat: int = 4,
    n_lon: int = 4,
    precip_fill: float = 10.0,
    temp_fill: float = 20.0,
) -> xr.Dataset:
    return xr.Dataset(
        {
            "precipitation": xr.DataArray(
                np.full(
                    (n_members, n_times, n_lat, n_lon), precip_fill, dtype=np.float32
                ),
                dims=["member", "valid_time", "latitude", "longitude"],
                coords={
                    "member": np.arange(n_members),
                    "valid_time": [
                        datetime(2026, 4, 1, h, tzinfo=UTC) for h in range(n_times)
                    ],
                    "latitude": np.linspace(46.0, 48.0, n_lat),
                    "longitude": np.linspace(6.0, 10.0, n_lon),
                },
            ),
            "temperature": xr.DataArray(
                np.full(
                    (n_members, n_times, n_lat, n_lon), temp_fill, dtype=np.float32
                ),
                dims=["member", "valid_time", "latitude", "longitude"],
                coords={
                    "member": np.arange(n_members),
                    "valid_time": [
                        datetime(2026, 4, 1, h, tzinfo=UTC) for h in range(n_times)
                    ],
                    "latitude": np.linspace(46.0, 48.0, n_lat),
                    "longitude": np.linspace(6.0, 10.0, n_lon),
                },
            ),
        }
    )


def _make_basin(station_id: StationId) -> Basin:
    return Basin(
        id=BasinId(uuid.uuid4()),
        code="test_basin",
        name="Test Basin",
        geometry=box(6.0, 46.0, 10.0, 48.0),
        area_km2=100.0,
        attributes=None,
        band_geometries=None,
        created_at=ensure_utc(datetime(2026, 1, 1, tzinfo=UTC)),
        network="test",
    )


def _make_config(station_id: StationId) -> StationWeatherSource:
    return StationWeatherSource(
        station_id=station_id,
        nwp_source="icon_ch2_eps",
        extraction_type=SpatialRepresentation.BASIN_AVERAGE,
        status=WeatherSourceStatus.ACTIVE,
        role=WeatherSourceRole.FORECAST,
    )


class TestExactExtractGridExtractor:
    def test_protocol_conformance(self) -> None:
        assert isinstance(ExactExtractGridExtractor(), GridExtractor)

    def test_basic_extraction(self) -> None:
        extractor = ExactExtractGridExtractor()
        grid = _make_grid()
        sid = StationId(uuid.uuid4())
        basin = _make_basin(sid)
        config = _make_config(sid)
        ct = ensure_utc(datetime(2026, 4, 1, tzinfo=UTC))

        result = extractor.extract(grid, [config], {sid: basin}, ct, "icon_ch2_eps")

        assert sid in result
        forecast = result[sid]
        assert isinstance(forecast, BasinAverageForecast)
        assert forecast.nwp_source == "icon_ch2_eps"
        assert forecast.cycle_time == ct

        df = forecast.values
        precip_vals = df.filter(pl.col("parameter") == "precipitation")["value"]
        assert all(abs(v - 10.0) < 0.1 for v in precip_vals)
        temp_vals = df.filter(pl.col("parameter") == "temperature")["value"]
        assert all(abs(v - 20.0) < 0.1 for v in temp_vals)

    def test_multiple_basins(self) -> None:
        extractor = ExactExtractGridExtractor()
        grid = _make_grid()
        sid1 = StationId(uuid.uuid4())
        sid2 = StationId(uuid.uuid4())
        ct = ensure_utc(datetime(2026, 4, 1, tzinfo=UTC))

        result = extractor.extract(
            grid,
            [_make_config(sid1), _make_config(sid2)],
            {sid1: _make_basin(sid1), sid2: _make_basin(sid2)},
            ct,
            "icon_ch2_eps",
        )
        assert len(result) == 2
        assert sid1 in result
        assert sid2 in result

    def test_ensemble_members_preserved(self) -> None:
        extractor = ExactExtractGridExtractor()
        grid = _make_grid(n_members=21)
        sid = StationId(uuid.uuid4())
        ct = ensure_utc(datetime(2026, 4, 1, tzinfo=UTC))

        result = extractor.extract(
            grid, [_make_config(sid)], {sid: _make_basin(sid)}, ct, "icon_ch2_eps"
        )
        df = result[sid].values
        unique_members = df["member_id"].unique().sort()
        assert len(unique_members) == 21

    def test_missing_basin_skipped(self) -> None:
        extractor = ExactExtractGridExtractor()
        grid = _make_grid()
        sid1 = StationId(uuid.uuid4())
        sid2 = StationId(uuid.uuid4())
        ct = ensure_utc(datetime(2026, 4, 1, tzinfo=UTC))

        result = extractor.extract(
            grid,
            [_make_config(sid1), _make_config(sid2)],
            {sid1: _make_basin(sid1)},
            ct,
            "icon_ch2_eps",
        )
        assert sid1 in result
        assert sid2 not in result

    def test_empty_basins_raises_extraction_error(self) -> None:
        extractor = ExactExtractGridExtractor()
        grid = _make_grid()
        sid = StationId(uuid.uuid4())
        ct = ensure_utc(datetime(2026, 4, 1, tzinfo=UTC))

        with pytest.raises(ExtractionError):
            extractor.extract(grid, [_make_config(sid)], {}, ct, "icon_ch2_eps")

    def test_valid_time_utc(self) -> None:
        extractor = ExactExtractGridExtractor()
        grid = _make_grid()
        sid = StationId(uuid.uuid4())
        ct = ensure_utc(datetime(2026, 4, 1, tzinfo=UTC))

        result = extractor.extract(
            grid, [_make_config(sid)], {sid: _make_basin(sid)}, ct, "icon_ch2_eps"
        )
        df = result[sid].values
        assert df["valid_time"].dtype == pl.Datetime("us", "UTC")

    def test_dataframe_row_count(self) -> None:
        n_members = 3
        n_times = 2
        n_params = 2  # precipitation + temperature
        extractor = ExactExtractGridExtractor()
        grid = _make_grid(n_members=n_members, n_times=n_times)
        sid = StationId(uuid.uuid4())
        ct = ensure_utc(datetime(2026, 4, 1, tzinfo=UTC))

        result = extractor.extract(
            grid, [_make_config(sid)], {sid: _make_basin(sid)}, ct, "icon_ch2_eps"
        )
        df = result[sid].values
        expected_rows = n_members * n_times * n_params
        assert len(df) == expected_rows


def _make_out_of_extent_basin(station_id: StationId) -> Basin:
    return Basin(
        id=BasinId(uuid.uuid4()),
        code="out_of_extent",
        name="Out of Extent",
        geometry=box(29.9, 59.9, 30.1, 60.1),
        area_km2=100.0,
        attributes=None,
        band_geometries=None,
        created_at=ensure_utc(datetime(2026, 1, 1, tzinfo=UTC)),
        network="test",
    )


class TestOutOfExtent:
    def test_polygon_outside_grid_extent_raises(self) -> None:
        extractor = ExactExtractGridExtractor()
        grid = _make_grid()
        sid = StationId(uuid.uuid4())
        ct = ensure_utc(datetime(2026, 4, 1, tzinfo=UTC))
        with pytest.raises(ExtractionError, match="outside grid extent"):
            extractor.extract(
                grid,
                [_make_config(sid)],
                {sid: _make_out_of_extent_basin(sid)},
                ct,
                "icon_ch2_eps",
            )

    def test_out_of_extent_message_lists_all_offenders(self) -> None:
        extractor = ExactExtractGridExtractor()
        grid = _make_grid()
        sid_a = StationId(uuid.uuid4())
        sid_b = StationId(uuid.uuid4())
        ct = ensure_utc(datetime(2026, 4, 1, tzinfo=UTC))
        with pytest.raises(ExtractionError) as exc_info:
            extractor.extract(
                grid,
                [_make_config(sid_a), _make_config(sid_b)],
                {
                    sid_a: _make_out_of_extent_basin(sid_a),
                    sid_b: _make_out_of_extent_basin(sid_b),
                },
                ct,
                "icon_ch2_eps",
            )
        msg = str(exc_info.value)
        assert str(sid_a) in msg and str(sid_b) in msg


class TestNaiveDatetimeLocalizedToUtc:
    def test_naive_datetime_localized_to_utc(self) -> None:
        # ICON valid_times are UTC. The parsed cube carries tz-naive values
        # (numpy.datetime64 / naive datetime); they are localized to UTC, not
        # shifted, and not rejected.
        from sapphire_flow.preprocessing.exact_extract_grid_extractor import (
            _to_utc_datetime,
        )

        result = _to_utc_datetime(datetime(2026, 4, 1, 0, 0))
        assert result == datetime(2026, 4, 1, 0, 0, tzinfo=UTC)

    def test_naive_numpy_datetime64_localized_to_utc(self) -> None:
        from sapphire_flow.preprocessing.exact_extract_grid_extractor import (
            _to_utc_datetime,
        )

        result = _to_utc_datetime(np.datetime64("2026-04-01T00:00:00"))
        assert result == datetime(2026, 4, 1, 0, 0, tzinfo=UTC)


# ---------------------------------------------------------------------------
# Plan 809 T2: valid_times are passed to exact_extract as bands. The oracle is
# the previous implementation: one exact_extract call per 2D slice.
# ---------------------------------------------------------------------------

_BASINS = [
    box(6.3, 46.4, 7.7, 47.1),  # edges cut through cells: fractional coverage
    box(8.0, 46.0, 9.5, 47.9),
    box(6.01, 46.01, 6.02, 46.02),  # inside a single cell
    box(9.0, 47.0, 14.0, 49.0),  # partly outside the grid
]


def _field_grid(
    *,
    n_times: int,
    n_members: int | None = 2,
    descending_lat: bool = True,
    nan_fraction: float = 0.1,
    tz_aware: bool = False,
) -> xr.Dataset:
    rng = np.random.default_rng(3)
    lat = np.linspace(48.0, 46.0, 25) if descending_lat else np.linspace(46.0, 48.0, 25)
    lon = np.linspace(6.0, 10.0, 33)
    if tz_aware:
        times: Any = [datetime(2026, 4, 1, h, tzinfo=UTC) for h in range(n_times)]
    else:
        times = np.datetime64("2026-04-01T00:00", "ns") + np.arange(n_times) * (
            np.timedelta64(1, "D")
        )
    dims = ["valid_time", "latitude", "longitude"]
    shape: tuple[int, ...] = (n_times, lat.size, lon.size)
    coords: dict[str, Any] = {"valid_time": times, "latitude": lat, "longitude": lon}
    if n_members is not None:
        dims.insert(0, "member")
        shape = (n_members, *shape)
        coords["member"] = np.arange(n_members)

    def field(offset: float) -> xr.DataArray:
        data = (rng.normal(size=shape) * 3 + offset).astype(np.float32)
        data[rng.random(shape) < nan_fraction] = np.nan
        return xr.DataArray(data, dims=dims, coords=coords)

    return xr.Dataset({"precipitation": field(2.0), "temperature": field(10.0)})


def _reference_extract(
    grid: xr.Dataset,
    configs: list[StationWeatherSource],
    basins: dict[StationId, Basin],
) -> dict[StationId, pl.DataFrame]:
    gdf = gpd.GeoDataFrame(
        {"station_id": [str(c.station_id) for c in configs]},
        geometry=[basins[c.station_id].geometry for c in configs],
        crs="EPSG:4326",
    )
    grid = grid.rio.set_spatial_dims(x_dim="longitude", y_dim="latitude").rio.write_crs(
        "EPSG:4326"
    )
    has_member = "member" in grid.dims
    members = grid["member"].values if has_member else np.array([0])
    rows: dict[StationId, list[dict[str, Any]]] = {c.station_id: [] for c in configs}
    for param in grid.data_vars:
        for member in members:
            for vt in grid["valid_time"].values:
                sel: dict[str, Any] = {"valid_time": vt}
                if has_member:
                    sel["member"] = member
                got = exact_extract(
                    grid[param].sel(**sel), gdf, ops=["mean"], output="pandas"
                )
                for pos, cfg in enumerate(configs):
                    rows[cfg.station_id].append(
                        {
                            "valid_time": _to_utc_datetime(vt),
                            "parameter": str(param),
                            "member_id": int(member),
                            "value": float(got.iloc[pos]["mean"]),
                        }
                    )
    out: dict[StationId, pl.DataFrame] = {}
    for cfg in configs:
        r = rows[cfg.station_id]
        gone = {
            m
            for m in {x["member_id"] for x in r}
            if all(math.isnan(x["value"]) for x in r if x["member_id"] == m)
        }
        out[cfg.station_id] = pl.DataFrame(
            [x for x in r if x["member_id"] not in gone],
            schema={
                "valid_time": pl.Datetime("us", "UTC"),
                "parameter": pl.Utf8,
                "member_id": pl.Int64,
                "value": pl.Float64,
            },
        )
    return out


def _basins_for(
    geoms: list[Any],
) -> tuple[list[StationWeatherSource], dict[StationId, Basin]]:
    sids = [StationId(uuid.uuid4()) for _ in geoms]
    basins = {}
    for sid, geom in zip(sids, geoms, strict=True):
        basin = _make_basin(sid)
        basins[sid] = Basin(
            id=basin.id,
            code=basin.code,
            name=basin.name,
            geometry=geom,
            area_km2=basin.area_km2,
            attributes=None,
            band_geometries=None,
            created_at=basin.created_at,
            network=basin.network,
        )
    return [_make_config(s) for s in sids], basins


_CT = ensure_utc(datetime(2026, 4, 1, tzinfo=UTC))


def _assert_same_as_per_slice(
    grid: xr.Dataset, *, band_chunk: int | None = None, geoms: list[Any] | None = None
) -> None:
    configs, basins = _basins_for(geoms or _BASINS)
    extractor = (
        ExactExtractGridExtractor()
        if band_chunk is None
        else ExactExtractGridExtractor(band_chunk)
    )
    got = extractor.extract(grid, configs, basins, _CT, "src")
    want = _reference_extract(grid, configs, basins)
    assert set(got) == set(want)
    for sid, forecast in got.items():
        # Exactly equal, NaN included: same row order, same exactextract maths.
        assert_frame_equal(forecast.values, want[sid], check_exact=True)


class TestTimeBandsEqualPerSliceExtraction:
    @pytest.mark.parametrize(
        ("n_times", "band_chunk"), [(5, 1), (5, 2), (5, 31), (12, 5), (12, 12)]
    )
    def test_member_grid_matches_per_slice_path(
        self, n_times: int, band_chunk: int
    ) -> None:
        # 12 bands crosses band_9 -> band_10, where a name-sorted read would reorder.
        _assert_same_as_per_slice(_field_grid(n_times=n_times), band_chunk=band_chunk)

    def test_single_slice_grid_matches(self) -> None:
        # One band is returned as the column "mean", not "band_1_mean".
        _assert_same_as_per_slice(_field_grid(n_times=1))

    def test_grid_without_member_dim_matches(self) -> None:
        _assert_same_as_per_slice(_field_grid(n_times=4, n_members=None), band_chunk=3)

    def test_ascending_latitude_matches(self) -> None:
        _assert_same_as_per_slice(_field_grid(n_times=3, descending_lat=False))

    def test_tz_aware_times_match(self) -> None:
        _assert_same_as_per_slice(_field_grid(n_times=3, tz_aware=True))

    def test_dask_backed_grid_matches(self) -> None:
        grid = _field_grid(n_times=6).chunk({"valid_time": 2})
        _assert_same_as_per_slice(grid, band_chunk=4)

    def test_empty_time_range_matches(self) -> None:
        # A read with no data in range reaches the extractor with zero valid_times.
        _assert_same_as_per_slice(_field_grid(n_times=3).isel(valid_time=slice(0, 0)))

    def test_member_that_is_all_nan_is_dropped_like_before(self) -> None:
        grid = _field_grid(n_times=3)
        grid["precipitation"][1] = np.nan
        grid["temperature"][1] = np.nan
        _assert_same_as_per_slice(grid)
        configs, basins = _basins_for(_BASINS[:2])
        result = ExactExtractGridExtractor().extract(grid, configs, basins, _CT, "src")
        members = result[configs[0].station_id].values["member_id"].unique().to_list()
        assert members == [0]


class TestBandChunking:
    @pytest.mark.parametrize(
        ("n_times", "band_chunk"), [(7, 3), (7, 7), (7, 100), (4, 1)]
    )
    def test_exact_extract_is_called_per_chunk_with_at_most_band_chunk_bands(
        self, monkeypatch: pytest.MonkeyPatch, n_times: int, band_chunk: int
    ) -> None:
        calls: list[int] = []

        def spy(da: xr.DataArray, *args: Any, **kwargs: Any) -> Any:
            calls.append(da.sizes["valid_time"])
            return exact_extract(da, *args, **kwargs)

        monkeypatch.setattr(module, "exact_extract", spy)
        configs, basins = _basins_for(_BASINS[:2])
        grid = _field_grid(n_times=n_times, n_members=2)
        ExactExtractGridExtractor(band_chunk).extract(grid, configs, basins, _CT, "src")
        per_series = math.ceil(n_times / band_chunk)
        assert len(calls) == 2 * 2 * per_series  # parameters x members x chunks
        assert max(calls) == min(band_chunk, n_times)
        assert sum(calls) == 2 * 2 * n_times

    def test_band_chunk_must_be_positive(self) -> None:
        with pytest.raises(ValueError, match="band_chunk"):
            ExactExtractGridExtractor(0)

    def test_outside_polygon_still_raises_once_listing_all(self) -> None:
        configs, basins = _basins_for(
            [_BASINS[0], box(29.9, 59.9, 30.1, 60.1), box(-30.0, -60.0, -29.0, -59.0)]
        )
        with pytest.raises(ExtractionError, match="outside grid extent") as err:
            ExactExtractGridExtractor().extract(
                _field_grid(n_times=3), configs, basins, _CT, "src"
            )
        assert str(configs[1].station_id) in str(err.value)
        assert str(configs[2].station_id) in str(err.value)
        assert str(configs[0].station_id) not in str(err.value)
