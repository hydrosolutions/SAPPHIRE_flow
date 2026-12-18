from __future__ import annotations

import math
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import dask
import dask.array as da
import numpy as np
import polars as pl
import pytest
import shapely
import xarray as xr
from dask.callbacks import Callback
from polars.testing import assert_frame_equal
from shapely.geometry import MultiPolygon, Point, box
from structlog.testing import capture_logs

from sapphire_flow.adapters.meteoswiss_nwp import MeteoSwissNwpAdapter
from sapphire_flow.exceptions import ExtractionError
from sapphire_flow.preprocessing.exact_extract_grid_extractor import _to_utc_datetime
from sapphire_flow.preprocessing.mesh_basin_extractor import MeshBasinExtractor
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

# A tiny synthetic unstructured mesh of 4 cell centres (lon, lat). NOT a lat/lon
# grid — this is the (valid_time, member, values) layout the real ICON cube uses.
_CELL_LON = np.array([6.0, 6.1, 8.0, 8.1], dtype=np.float64)
_CELL_LAT = np.array([46.0, 46.1, 48.0, 48.1], dtype=np.float64)
# Basin box(5.9, 45.9, 6.2, 46.2) encloses exactly cells 0 and 1.
_BASIN_TWO_CELLS = box(5.9, 45.9, 6.2, 46.2)


def _make_mesh(
    values_3d: np.ndarray,
    *,
    param: str = "precipitation",
    lon: np.ndarray = _CELL_LON,
    lat: np.ndarray = _CELL_LAT,
) -> xr.Dataset:
    n_members, n_times, _ = values_3d.shape
    return xr.Dataset(
        {
            param: xr.DataArray(
                values_3d.astype(np.float64),
                dims=["member", "valid_time", "values"],
                coords={
                    "member": np.arange(n_members),
                    "valid_time": [
                        datetime(2026, 4, 1, h, tzinfo=UTC) for h in range(n_times)
                    ],
                    "latitude": ("values", lat),
                    "longitude": ("values", lon),
                },
            )
        }
    )


def _broadcast_cells(
    cell_values: list[float], n_members: int, n_times: int
) -> np.ndarray:
    base = np.array(cell_values, dtype=np.float64)
    return np.broadcast_to(base, (n_members, n_times, base.size)).copy()


def _make_basin(geometry: object) -> Basin:
    return Basin(
        id=BasinId(uuid.uuid4()),
        code="test_basin",
        name="Test Basin",
        geometry=geometry,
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


_CT = ensure_utc(datetime(2026, 4, 1, tzinfo=UTC))


class TestMeshKnownAnswer:
    def test_known_answer_basin_mean(self) -> None:
        # Cells 0,1 (in basin) carry 10 and 30 → count-weighted mean 20.0.
        mesh = _make_mesh(_broadcast_cells([10.0, 30.0, 100.0, 200.0], 3, 2))
        sid = StationId(uuid.uuid4())
        result = MeshBasinExtractor().extract(
            mesh,
            [_make_config(sid)],
            {sid: _make_basin(_BASIN_TWO_CELLS)},
            _CT,
            "icon_ch2_eps",
        )
        df = result[sid].values
        assert df.height == 3 * 2  # members × valid_times, one param
        assert df["value"].to_list() == [20.0] * 6


class TestMeshOutOfExtentAndNanParity:
    def test_out_of_extent_raises(self) -> None:
        mesh = _make_mesh(_broadcast_cells([10.0, 30.0, 100.0, 200.0], 2, 2))
        sid = StationId(uuid.uuid4())
        # Far outside the mesh domain → nearest cell well beyond the threshold.
        far_basin = _make_basin(box(29.9, 59.9, 30.1, 60.1))
        with pytest.raises(ExtractionError, match="outside grid extent"):
            MeshBasinExtractor().extract(
                mesh, [_make_config(sid)], {sid: far_basin}, _CT, "icon_ch2_eps"
            )

    def test_single_all_nan_member_dropped(self) -> None:
        values = _broadcast_cells([10.0, 30.0, 100.0, 200.0], 3, 2)
        # Member 0 is all-NaN over the basin's cells (0 and 1) → that member
        # is dropped; members 1 and 2 retained.
        values[0, :, 0:2] = np.nan
        mesh = _make_mesh(values)
        sid = StationId(uuid.uuid4())
        result = MeshBasinExtractor().extract(
            mesh,
            [_make_config(sid)],
            {sid: _make_basin(_BASIN_TWO_CELLS)},
            _CT,
            "icon_ch2_eps",
        )
        members = set(result[sid].values["member_id"].to_list())
        assert members == {1, 2}
        assert result[sid].values["value"].to_list() == [20.0] * 4

    def test_all_members_missing_raises(self) -> None:
        values = _broadcast_cells([10.0, 30.0, 100.0, 200.0], 2, 2)
        values[:, :, 0:2] = np.nan  # every member NaN over the basin's cells
        mesh = _make_mesh(values)
        sid = StationId(uuid.uuid4())
        with pytest.raises(ExtractionError, match="outside grid extent"):
            MeshBasinExtractor().extract(
                mesh,
                [_make_config(sid)],
                {sid: _make_basin(_BASIN_TWO_CELLS)},
                _CT,
                "icon_ch2_eps",
            )


class TestMeshOutputSchema:
    def test_output_schema_matches_basin_average_forecast(self) -> None:
        mesh = _make_mesh(_broadcast_cells([10.0, 30.0, 100.0, 200.0], 2, 2))
        sid = StationId(uuid.uuid4())
        result = MeshBasinExtractor().extract(
            mesh,
            [_make_config(sid)],
            {sid: _make_basin(_BASIN_TWO_CELLS)},
            _CT,
            "icon_ch2_eps",
        )
        forecast = result[sid]
        assert isinstance(forecast, BasinAverageForecast)
        assert forecast.nwp_source == "icon_ch2_eps"
        assert forecast.cycle_time == _CT
        assert dict(forecast.values.schema) == {
            "valid_time": pl.Datetime("us", "UTC"),
            "parameter": pl.Utf8,
            "member_id": pl.Int64,
            "value": pl.Float64,
        }


class TestMeshNearestCellFallback:
    def test_sub_cell_basin_snaps_to_nearest_cell(self) -> None:
        # A basin too small to capture any centroid, but within
        # _MAX_NEAREST_CELL_DEG of cell 0 (6.0, 46.0, value 10) → snaps to it.
        mesh = _make_mesh(_broadcast_cells([10.0, 30.0, 100.0, 200.0], 2, 2))
        sid = StationId(uuid.uuid4())
        tiny_basin = _make_basin(box(6.02, 46.02, 6.03, 46.03))
        result = MeshBasinExtractor().extract(
            mesh, [_make_config(sid)], {sid: tiny_basin}, _CT, "icon_ch2_eps"
        )
        assert result[sid].values["value"].to_list() == [10.0] * 4


_REAL_FIXTURE_DIR = (
    Path(__file__).parent.parent.parent
    / "fixtures"
    / "meteoswiss_nwp"
    / "icon_ch2_eps_202604231200"
)


@pytest.fixture(scope="module")
def real_cube(tmp_path_factory: pytest.TempPathFactory) -> xr.Dataset:
    files = sorted(_REAL_FIXTURE_DIR.glob("*.grib2"))
    if not files:
        pytest.skip(f"fixtures not found at {_REAL_FIXTURE_DIR}")
    import httpx

    transport = httpx.MockTransport(lambda _req: httpx.Response(404))
    client = httpx.Client(transport=transport, base_url="https://dummy")
    adapter = MeteoSwissNwpAdapter(
        stac_base_url="https://data.geo.admin.ch/api/stac/v1",
        stac_collection="ch.meteoschweiz.ogd-forecasting-icon-ch2",
        scratch_path=tmp_path_factory.mktemp("scratch"),
        http_client=client,
    )
    # Feed the raw parsed cube EXACTLY as run_forecast_cycle_flow does:
    # no manual localization. cfgrib yields tz-naive datetime64 valid_time;
    # the extractor must localize it to UTC internally (ICON times are UTC).
    return adapter._parse_grib_files(files)


class TestMeshRealFixtureEndToEnd:
    def test_real_mesh_parse_attach_extract(self, real_cube: xr.Dataset) -> None:
        sid = StationId(uuid.uuid4())
        # A CH basin spanning many mesh cells.
        basin = _make_basin(box(7.0, 46.5, 8.0, 47.5))
        result = MeshBasinExtractor().extract(
            real_cube, [_make_config(sid)], {sid: basin}, _CT, "icon_ch2_eps"
        )
        assert isinstance(result[sid], BasinAverageForecast)
        df = result[sid].values
        assert df.height > 0
        assert dict(df.schema) == {
            "valid_time": pl.Datetime("us", "UTC"),
            "parameter": pl.Utf8,
            "member_id": pl.Int64,
            "value": pl.Float64,
        }
        # All 21 ICON-CH2-EPS members survive for a well-covered CH basin.
        assert set(df["member_id"].to_list()) == set(range(21))
        assert set(df["parameter"].to_list()) == {"precipitation", "temperature"}


# ---------------------------------------------------------------------------
# Plan 809: batch extraction equivalence.
#
# `_reference_extract` is the per-station implementation that the batch
# extractor replaced (one xarray mean per station and parameter, rows built one
# by one). With `float64=True` the grid is cast before the mean, which is what
# the batch code computes. With `float64=False` it is the production path of
# old: xarray accumulates float32 data in float32.
# ---------------------------------------------------------------------------


def _reference_extract(
    grid: xr.Dataset,
    configs: list[StationWeatherSource],
    basins: dict[StationId, Basin],
    *,
    float64: bool = True,
) -> dict[StationId, pl.DataFrame]:
    if float64:
        grid = grid.astype(np.float64)
    grid = grid.load()
    valid = [c for c in configs if c.station_id in basins]
    cell_points = shapely.points(
        np.asarray(grid["longitude"].values, dtype=np.float64),
        np.asarray(grid["latitude"].values, dtype=np.float64),
    )
    cells = MeshBasinExtractor()._assign_cells(valid, basins, cell_points)
    has_member = "member" in grid.dims
    members = grid["member"].values if has_member else np.array([0])
    rows: dict[StationId, list[dict[str, Any]]] = {c.station_id: [] for c in valid}
    for param in grid.data_vars:
        for cfg in valid:
            idx = cells[cfg.station_id]
            n_t = grid.sizes["valid_time"]
            if idx.size == 0:
                mat = np.full((len(members), n_t), np.nan)
            else:
                mean = grid[param].isel(values=idx).mean(dim="values", skipna=True)
                dims = ("member", "valid_time") if has_member else ("valid_time",)
                mat = np.asarray(mean.transpose(*dims).values, dtype=np.float64)
                mat = mat.reshape(len(members), n_t)
            for mpos, mval in enumerate(members):
                for tpos, vt in enumerate(grid["valid_time"].values):
                    rows[cfg.station_id].append(
                        {
                            "valid_time": _to_utc_datetime(vt),
                            "parameter": str(param),
                            "member_id": int(mval),
                            "value": float(mat[mpos, tpos]),
                        }
                    )
    out: dict[StationId, pl.DataFrame] = {}
    gone_all: list[str] = []
    for cfg in valid:
        r = rows[cfg.station_id]
        ids = {x["member_id"] for x in r}
        gone = {
            m
            for m in ids
            if all(math.isnan(x["value"]) for x in r if x["member_id"] == m)
        }
        if gone and len(gone) == len(ids):
            gone_all.append(str(cfg.station_id))
        out[cfg.station_id] = pl.DataFrame(
            [x for x in r if x["member_id"] not in gone],
            schema={
                "valid_time": pl.Datetime("us", "UTC"),
                "parameter": pl.Utf8,
                "member_id": pl.Int64,
                "value": pl.Float64,
            },
        )
    if gone_all:
        raise ExtractionError(f"polygon(s) outside grid extent: {gone_all}")
    return out


def _assert_matches(
    new: dict[StationId, Any],
    reference: dict[StationId, pl.DataFrame],
    *,
    atol: float = 1e-6,
    rtol: float = 1e-6,
) -> None:
    assert set(new) == set(reference)
    for sid, forecast in new.items():
        got, want = forecast.values, reference[sid]
        # Everything but the value (row set, order, ids, times) is exact.
        assert_frame_equal(got.drop("value"), want.drop("value"))
        np.testing.assert_allclose(
            got["value"].to_numpy(),
            want["value"].to_numpy(),
            atol=atol,
            rtol=rtol,
            equal_nan=True,
        )


def _extract(
    grid: xr.Dataset,
    basins: dict[StationId, Basin],
    *,
    slab_steps: int | None = None,
    configs: list[StationWeatherSource] | None = None,
) -> dict[StationId, Any]:
    extractor = (
        MeshBasinExtractor() if slab_steps is None else MeshBasinExtractor(slab_steps)
    )
    return extractor.extract(
        grid,
        configs or [_make_config(sid) for sid in basins],
        basins,
        _CT,
        "icon_ch2_eps",
    )


def _lattice_mesh(
    *,
    n_members: int = 3,
    n_times: int = 7,
    nan_fraction: float = 0.2,
    seed: int = 7,
    with_member: bool = True,
) -> xr.Dataset:
    # A shuffled 0.05-degree lattice of cell centres: unstructured order, known
    # geometry, two parameters on very different scales, float32 like GRIB.
    rng = np.random.default_rng(seed)
    lon_g, lat_g = np.meshgrid(np.arange(60) * 0.05 + 6.0, np.arange(40) * 0.05 + 46.0)
    order = rng.permutation(lon_g.size)
    lon, lat = lon_g.ravel()[order], lat_g.ravel()[order]
    shape = (n_times, n_members, lon.size) if with_member else (n_times, lon.size)
    dims = (
        ["valid_time", "member", "values"] if with_member else ["valid_time", "values"]
    )
    coords: dict[str, Any] = {
        "valid_time": np.array(["2026-04-01T00:00"] * n_times, dtype="datetime64[ns]")
        + np.arange(n_times) * np.timedelta64(1, "h"),
        "latitude": ("values", lat),
        "longitude": ("values", lon),
    }
    if with_member:
        coords["member"] = np.arange(n_members)

    def field(scale: float, offset: float) -> xr.DataArray:
        data = (rng.normal(size=shape) * scale + offset).astype(np.float32)
        data[rng.random(shape) < nan_fraction] = np.nan
        return xr.DataArray(data, dims=dims, coords=coords)

    return xr.Dataset(
        {"precipitation": field(2.0, 1.0), "temperature": field(5.0, 2.5)}
    )


def _lattice_basins() -> dict[StationId, Basin]:
    # Lattice cell (i, j) sits at lon 6.0 + 0.05 i, lat 46.0 + 0.05 j.
    shapes = [
        box(6.2, 46.2, 8.0, 47.0),
        box(7.0, 46.5, 8.5, 47.5),
        MultiPolygon([box(6.0, 46.0, 6.3, 46.3), box(8.0, 47.0, 8.3, 47.3)]),
        # exactly one cell centre (6.5, 46.5) inside
        box(6.49, 46.49, 6.51, 46.51),
        # no centre inside; the nearest centre (7.25, 46.75) is 0.02 deg away
        box(7.265, 46.745, 7.275, 46.755),
    ]
    return {StationId(uuid.uuid4()): _make_basin(g) for g in shapes}


def _cell_at(grid: xr.Dataset, lon: float, lat: float) -> int:
    hit = np.isclose(grid["longitude"].values, lon) & np.isclose(
        grid["latitude"].values, lat
    )
    return int(np.flatnonzero(hit)[0])


class TestMeshBatchEquivalence:
    @pytest.mark.parametrize("slab_steps", [1, 3, 7, 8, 100])
    def test_matches_float64_reference_on_synthetic_mesh(self, slab_steps: int) -> None:
        grid = _lattice_mesh(n_times=7)
        basins = _lattice_basins()
        configs = [_make_config(sid) for sid in basins]
        _assert_matches(
            _extract(grid, basins, slab_steps=slab_steps, configs=configs),
            _reference_extract(grid, configs, basins),
        )

    def test_matches_reference_without_member_dim(self) -> None:
        grid = _lattice_mesh(with_member=False)
        basins = _lattice_basins()
        configs = [_make_config(sid) for sid in basins]
        result = _extract(grid, basins, slab_steps=3, configs=configs)
        _assert_matches(result, _reference_extract(grid, configs, basins))
        member_ids = next(iter(result.values())).values["member_id"]
        assert set(member_ids.to_list()) == {0}

    def test_matches_reference_on_dask_backed_grid(self) -> None:
        grid = _lattice_mesh().chunk({"valid_time": 2, "member": 1})
        basins = _lattice_basins()
        configs = [_make_config(sid) for sid in basins]
        _assert_matches(
            _extract(grid, basins, slab_steps=3, configs=configs),
            _reference_extract(grid, configs, basins),
        )

    def test_matches_reference_on_real_grib_cube(self, real_cube: xr.Dataset) -> None:
        # Real ICON mesh (283,876 cells, 21 members, dask-backed, one all-NaN
        # precipitation step): a big basin, a medium one, a tiny box and a
        # sub-cell basin that may take the nearest-cell fallback.
        basins = {
            StationId(uuid.uuid4()): _make_basin(g)
            for g in (
                box(7.0, 46.5, 8.0, 47.5),
                box(8.5, 46.9, 8.8, 47.2),
                box(7.4, 46.8, 7.41, 46.81),
                box(8.001, 47.001, 8.0015, 47.0015),
            )
        }
        configs = [_make_config(sid) for sid in basins]
        _assert_matches(
            _extract(real_cube, basins, slab_steps=1, configs=configs),
            _reference_extract(real_cube, configs, basins),
        )

    def test_old_float32_path_stays_within_5e_4_of_batch_output(self) -> None:
        # Documented tolerance (Plan 809 D2): the old code summed float32 values
        # in float32, the batch code sums in float64. On a basin of ~2000 cells
        # with temperatures near 2-3 degC the two differ by float noise only.
        grid = _lattice_mesh(n_times=4, nan_fraction=0.05)
        basins = {StationId(uuid.uuid4()): _make_basin(box(6.0, 46.0, 8.9, 47.9))}
        configs = [_make_config(sid) for sid in basins]
        new = _extract(grid, basins, configs=configs)
        old = _reference_extract(grid, configs, basins, float64=False)
        sid = next(iter(basins))
        diff = np.abs(
            new[sid].values["value"].to_numpy() - old[sid]["value"].to_numpy()
        )
        assert np.nanmax(diff) < 5e-4

    def test_does_not_modify_the_input_grid(self) -> None:
        grid = _lattice_mesh().astype(np.float64)
        before = {name: v.values.copy() for name, v in grid.data_vars.items()}
        _extract(grid, _lattice_basins(), slab_steps=2)
        for name, expected in before.items():
            np.testing.assert_array_equal(grid[name].values, expected)


class TestMeshBatchNanContract:
    def test_partial_nan_cells_are_skipped_not_zero_filled(self) -> None:
        values = _broadcast_cells([10.0, 30.0, 100.0, 200.0], 2, 2)
        values[0, 0, 0] = np.nan  # member 0, step 0: only cell 1 (30.0) is left
        sid = StationId(uuid.uuid4())
        result = _extract(_make_mesh(values), {sid: _make_basin(_BASIN_TWO_CELLS)})
        got = result[sid].values["value"].to_list()
        assert got == [30.0, 20.0, 20.0, 20.0]

    def test_member_nan_in_every_parameter_is_dropped(self) -> None:
        grid = _lattice_mesh(nan_fraction=0.0)
        grid["precipitation"][:, 1, :] = np.nan
        grid["temperature"][:, 1, :] = np.nan
        sid = StationId(uuid.uuid4())
        with capture_logs() as logs:
            result = _extract(grid, {sid: _make_basin(box(6.2, 46.2, 8.0, 47.0))})
        df = result[sid].values
        assert sorted(set(df["member_id"].to_list())) == [0, 2]
        skipped = [e for e in logs if e["event"] == "extraction.member_skipped"]
        assert [(e["polygon_id"], e["member_id"]) for e in skipped] == [(str(sid), 1)]

    def test_member_nan_in_one_parameter_only_is_kept_as_nan_rows(self) -> None:
        grid = _lattice_mesh(nan_fraction=0.0)
        grid["precipitation"][:, 1, :] = np.nan
        sid = StationId(uuid.uuid4())
        df = _extract(grid, {sid: _make_basin(box(6.2, 46.2, 8.0, 47.0))})[sid].values
        member1 = df.filter(pl.col("member_id") == 1)
        precip = member1.filter(pl.col("parameter") == "precipitation")["value"]
        temp = member1.filter(pl.col("parameter") == "temperature")["value"]
        assert precip.is_nan().all() and precip.len() == 7
        assert temp.is_not_nan().all() and temp.len() == 7

    def test_single_step_nan_on_fallback_station_stays_a_nan_row(self) -> None:
        grid = _lattice_mesh(nan_fraction=0.0, n_times=3)
        basins = _lattice_basins()
        fallback_id = list(basins)[-1]
        # The fallback basin snaps to centre (7.25, 46.75): blank it at step 1,
        # member 2, precipitation only.
        grid["precipitation"][1, 2, _cell_at(grid, 7.25, 46.75)] = np.nan
        result = _extract(grid, basins, slab_steps=2)
        df = result[fallback_id].values
        nan_rows = df.filter(pl.col("value").is_nan())
        assert nan_rows.height == 1
        assert nan_rows["member_id"].to_list() == [2]
        assert nan_rows["parameter"].to_list() == ["precipitation"]
        assert df.height == 2 * 3 * 3  # nothing was dropped

    def test_single_cell_basin_returns_that_cell(self) -> None:
        grid = _lattice_mesh(nan_fraction=0.0, n_times=2)
        sid = StationId(uuid.uuid4())
        df = _extract(grid, {sid: _make_basin(box(6.49, 46.49, 6.51, 46.51))})[
            sid
        ].values
        cell = grid["temperature"].isel(values=_cell_at(grid, 6.5, 46.5))
        expected = cell.transpose("member", "valid_time").values.ravel()
        got = df.filter(pl.col("parameter") == "temperature")["value"].to_numpy()
        np.testing.assert_allclose(got, expected, rtol=1e-6)


class TestMeshBatchFailureContract:
    def test_out_of_extent_raised_once_listing_every_offender(self) -> None:
        grid = _lattice_mesh()
        good = StationId(uuid.uuid4())
        far_a, far_b = StationId(uuid.uuid4()), StationId(uuid.uuid4())
        basins = {
            far_a: _make_basin(box(29.9, 59.9, 30.1, 60.1)),
            good: _make_basin(box(6.2, 46.2, 8.0, 47.0)),
            far_b: _make_basin(box(-30.1, -60.1, -29.9, -59.9)),
        }
        with capture_logs() as logs, pytest.raises(ExtractionError) as err:
            _extract(grid, basins)
        assert str(far_a) in str(err.value) and str(far_b) in str(err.value)
        assert str(good) not in str(err.value)
        errors = [e for e in logs if e["event"] == "extraction.polygon_outside_extent"]
        assert len(errors) == 1
        assert errors[0]["polygon_ids"] == [str(far_a), str(far_b)]

    def test_station_without_basin_or_polygon_is_skipped(self) -> None:
        grid = _lattice_mesh(n_times=2)
        kept, no_basin, point_geom = (StationId(uuid.uuid4()) for _ in range(3))
        basins = {
            kept: _make_basin(box(6.2, 46.2, 8.0, 47.0)),
            point_geom: _make_basin(Point(7.0, 46.5)),
        }
        configs = [_make_config(s) for s in (kept, no_basin, point_geom)]
        with capture_logs() as logs:
            result = _extract(grid, basins, configs=configs)
        assert set(result) == {kept}
        skipped = {
            e["station_id"] for e in logs if e["event"] == "extraction.station_skipped"
        }
        assert skipped == {str(no_basin), str(point_geom)}
        done = next(e for e in logs if e["event"] == "extraction.completed")
        assert (done["stations_extracted"], done["stations_skipped"]) == (1, 2)

    def test_no_valid_station_raises(self) -> None:
        grid = _lattice_mesh(n_times=2)
        sid = StationId(uuid.uuid4())
        with pytest.raises(ExtractionError, match="No valid stations"):
            _extract(grid, {}, configs=[_make_config(sid)])

    def test_slab_steps_must_be_positive(self) -> None:
        with pytest.raises(ValueError, match="slab_steps"):
            MeshBasinExtractor(0)


class TestMeshBatchRowOrder:
    def test_rows_are_ordered_parameter_member_valid_time(self) -> None:
        # The value encodes (parameter, member, step): 100 p + 10 m + t.
        n_m, n_t = 2, 3
        times = np.array(["2026-04-01T00:00"] * n_t, dtype="datetime64[ns]") + (
            np.arange(n_t) * np.timedelta64(1, "h")
        )

        def one(p: int) -> xr.DataArray:
            m, t = np.meshgrid(np.arange(n_m), np.arange(n_t), indexing="ij")
            plane = (100 * p + 10 * m + t).astype(np.float64)
            data = np.broadcast_to(plane.T[:, :, None], (n_t, n_m, 4)).copy()
            return xr.DataArray(
                data,
                dims=["valid_time", "member", "values"],
                coords={
                    "valid_time": times,
                    "member": [5, 9],
                    "latitude": ("values", _CELL_LAT),
                    "longitude": ("values", _CELL_LON),
                },
            )

        grid = xr.Dataset({"precipitation": one(1), "temperature": one(2)})
        sid = StationId(uuid.uuid4())
        basins = {sid: _make_basin(_BASIN_TWO_CELLS)}
        df = _extract(grid, basins, slab_steps=2)[sid].values
        expected = [
            100 * p + 10 * m + t for p in (1, 2) for m in (0, 1) for t in range(3)
        ]
        assert df["value"].to_list() == [float(v) for v in expected]
        assert df["parameter"].to_list() == ["precipitation"] * 6 + ["temperature"] * 6
        assert df["member_id"].to_list() == [5, 5, 5, 9, 9, 9] * 2
        # tz-naive datetime64 is localised to UTC, not shifted.
        assert (
            df["valid_time"].to_list()
            == [datetime(2026, 4, 1, h, tzinfo=UTC) for h in (0, 1, 2)] * 4
        )


class _SlabRecorder(Callback):
    # Records, for every dask compute, which valid_time blocks it touched.
    def __init__(self) -> None:
        super().__init__()
        self.computes: list[set[int]] = []

    def _start(self, dsk: Any) -> None:
        self.computes.append(set())

    def _pretask(self, key: Any, dsk: Any, state: Any) -> None:
        if isinstance(key, tuple) and str(key[0]).startswith("src-"):
            self.computes[-1].add(key[1])


class TestMeshBatchBoundedMemory:
    @staticmethod
    def _lazy_grid(n_times: int) -> xr.Dataset:
        # One dask block per valid_time, so a compute touching k blocks has
        # materialised exactly k steps.
        base = _lattice_mesh(n_times=n_times, nan_fraction=0.0)
        lazy = {
            name: (
                v.dims,
                da.from_array(v.values, chunks=(1, *v.shape[1:]), name=f"src-{name}"),
            )
            for name, v in base.data_vars.items()
        }
        return base.assign(lazy)

    @pytest.mark.parametrize(("slab_steps", "n_times"), [(1, 5), (2, 5), (4, 9)])
    def test_no_compute_materialises_more_than_slab_steps(
        self, slab_steps: int, n_times: int
    ) -> None:
        grid = self._lazy_grid(n_times)
        sid = StationId(uuid.uuid4())
        basins = {sid: _make_basin(box(6.2, 46.2, 8.0, 47.0))}
        recorder = _SlabRecorder()
        with dask.config.set(scheduler="synchronous"), recorder:
            _extract(grid, basins, slab_steps=slab_steps)
        touched = [len(c) for c in recorder.computes if c]
        assert max(touched) == slab_steps
        # Every parameter is read once, slab by slab, and no step twice.
        assert len(touched) == 2 * math.ceil(n_times / slab_steps)
        assert sum(touched) == 2 * n_times
