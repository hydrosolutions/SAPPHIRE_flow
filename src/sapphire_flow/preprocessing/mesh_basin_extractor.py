# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false, reportPrivateUsage=false
from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

import geopandas as gpd
import numpy as np
import polars as pl
import shapely
import structlog
from scipy import sparse
from shapely.geometry import MultiPolygon, Polygon

from sapphire_flow.exceptions import ExtractionError
from sapphire_flow.preprocessing.exact_extract_grid_extractor import _to_utc_datetime
from sapphire_flow.types.weather import BasinAverageForecast

if TYPE_CHECKING:
    import xarray as xr

    from sapphire_flow.types.basin import Basin
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.ids import StationId
    from sapphire_flow.types.station import StationWeatherSource
    from sapphire_flow.types.weather import ElevationBandForecast

log = structlog.get_logger(__name__)

# Plan 087 D-fallback: a basin smaller than one ~2 km ICON cell captures zero
# cell centroids. It snaps to its nearest cell centre iff within this distance
# (~2x the mean cell spacing; ~2 km cell ~= 0.018 deg). Beyond it, the basin is
# out of the mesh domain and raises ExtractionError (out_of_extent parity). A
# distance threshold is used over bbox containment because the mesh domain is
# non-rectangular.
_MAX_NEAREST_CELL_DEG = 0.04

# Valid_times materialised at once per parameter. The default keeps the working
# set near 1.5 GB for 187 stations x 21 members x 2 parameters (Plan 809 D3).
_DEFAULT_SLAB_STEPS = 8

_ROW_SCHEMA = {
    "valid_time": pl.Datetime("us", "UTC"),
    "parameter": pl.Utf8,
    "member_id": pl.Int64,
    "value": pl.Float64,
}


class MeshBasinExtractor:
    """Point-in-polygon basin extraction over an unstructured ICON mesh.

    Assigns each of the cube's ``values``-dim cell centres to a basin by
    point-in-polygon, then takes an unweighted per-basin mean (NaN skipped)
    WITH NO REGRID, emitting the identical ``BasinAverageForecast`` schema as
    ``ExactExtractGridExtractor`` with the same out_of_extent / per-member-NaN
    contract and a small-basin nearest-cell fallback.
    """

    def __init__(self, slab_steps: int = _DEFAULT_SLAB_STEPS) -> None:
        if slab_steps < 1:
            raise ValueError(f"slab_steps must be >= 1, got {slab_steps}")
        self._slab_steps = slab_steps

    def extract(
        self,
        grid: xr.Dataset,
        configs: list[StationWeatherSource],
        basins: dict[StationId, Basin],
        cycle_time: UtcDatetime,
        nwp_source: str,
    ) -> dict[StationId, BasinAverageForecast | ElevationBandForecast]:
        t0 = time.perf_counter()
        parameters = [str(name) for name in grid.data_vars]

        if "latitude" not in grid.coords or "longitude" not in grid.coords:
            raise ExtractionError(
                "mesh grid is missing latitude/longitude coords on the values dim; "
                "coord-attach must run before MeshBasinExtractor"
            )

        log.info(
            "extraction.started",
            station_count=len(configs),
            parameter_count=len(parameters),
        )

        valid_configs: list[StationWeatherSource] = []
        skipped = 0
        for cfg in configs:
            if cfg.station_id not in basins:
                log.warning(
                    "extraction.station_skipped",
                    station_id=str(cfg.station_id),
                    reason="no basin geometry",
                )
                skipped += 1
                continue
            geom = basins[cfg.station_id].geometry
            if not isinstance(geom, (Polygon, MultiPolygon)):
                log.warning(
                    "extraction.station_skipped",
                    station_id=str(cfg.station_id),
                    reason="invalid geometry type",
                )
                skipped += 1
                continue
            valid_configs.append(cfg)

        if not valid_configs:
            raise ExtractionError(
                "No valid stations with basin geometries for extraction"
            )

        lon = np.asarray(grid["longitude"].values, dtype=np.float64)
        lat = np.asarray(grid["latitude"].values, dtype=np.float64)
        cell_points = shapely.points(lon, lat)

        cell_indices_by_station = self._assign_cells(valid_configs, basins, cell_points)

        has_member_dim = "member" in grid.dims
        members: np.ndarray[Any, Any] = (
            np.asarray(grid["member"].values, dtype=np.int64)
            if has_member_dim
            else np.array([0], dtype=np.int64)
        )
        valid_times = pl.Series(
            "valid_time",
            [_to_utc_datetime(vt) for vt in grid["valid_time"].values],
            dtype=pl.Datetime("us", "UTC"),
        )

        cells, indicator = self._indicator(
            [cell_indices_by_station[cfg.station_id] for cfg in valid_configs]
        )
        # means[param] has shape (station, member, valid_time); NaN where a
        # station has no cell with a finite value.
        means = {
            param: self._basin_means(
                grid[param],
                cells,
                indicator,
                n_stations=len(valid_configs),
                n_members=len(members),
                has_member_dim=has_member_dim,
            )
            for param in parameters
        }

        # A member is missing for a station when it is NaN in every parameter
        # and at every valid_time (not per parameter).
        missing = np.zeros((len(valid_configs), len(members)), dtype=bool)
        if parameters and len(valid_times) > 0:
            missing = np.logical_and.reduce(
                [np.isnan(m).all(axis=2) for m in means.values()]
            )

        out_of_extent = [
            str(cfg.station_id)
            for cfg, gone in zip(valid_configs, missing, strict=True)
            if gone.all()
        ]
        if out_of_extent:
            log.error(
                "extraction.polygon_outside_extent",
                polygon_ids=out_of_extent,
                cycle_time=str(cycle_time),
            )
            raise ExtractionError(f"polygon(s) outside grid extent: {out_of_extent}")

        output: dict[StationId, BasinAverageForecast | ElevationBandForecast] = {}
        for station_pos, cfg in enumerate(valid_configs):
            gone = missing[station_pos]
            for member_id in sorted(members[gone].tolist()):
                log.info(
                    "extraction.member_skipped",
                    polygon_id=str(cfg.station_id),
                    member_id=member_id,
                    cycle_time=str(cycle_time),
                )
            output[cfg.station_id] = BasinAverageForecast(
                nwp_source=nwp_source,
                cycle_time=cycle_time,
                values=self._station_frame(
                    {param: m[station_pos][~gone] for param, m in means.items()},
                    members[~gone],
                    valid_times,
                ),
            )

        duration_ms = round((time.perf_counter() - t0) * 1000, 1)
        log.info(
            "extraction.completed",
            duration_ms=duration_ms,
            stations_extracted=len(output),
            stations_skipped=skipped,
        )
        return output

    def _assign_cells(
        self,
        valid_configs: list[StationWeatherSource],
        basins: dict[StationId, Basin],
        cell_points: Any,
    ) -> dict[StationId, np.ndarray[Any, Any]]:
        cells_gdf = gpd.GeoDataFrame(
            {"cell": np.arange(len(cell_points))},
            geometry=gpd.GeoSeries(cell_points, crs="EPSG:4326"),
            crs="EPSG:4326",
        )
        basins_gdf = gpd.GeoDataFrame(
            {"station_idx": np.arange(len(valid_configs))},
            geometry=[basins[cfg.station_id].geometry for cfg in valid_configs],
            crs="EPSG:4326",
        )
        joined = gpd.sjoin(cells_gdf, basins_gdf, predicate="within", how="inner")

        result: dict[StationId, np.ndarray[Any, Any]] = {}
        tree: shapely.STRtree | None = None
        for station_idx, cfg in enumerate(valid_configs):
            matched = joined.loc[joined["station_idx"] == station_idx, "cell"]
            if len(matched) > 0:
                result[cfg.station_id] = np.asarray(matched.to_numpy(), dtype=np.int64)
                continue
            # Small-basin fallback: nearest cell via shapely.STRtree.nearest.
            if tree is None:
                tree = shapely.STRtree(cell_points)
            point = basins[cfg.station_id].geometry.representative_point()
            nearest_idx = int(tree.nearest(point))
            distance = float(shapely.distance(point, cell_points[nearest_idx]))
            if distance <= _MAX_NEAREST_CELL_DEG:
                result[cfg.station_id] = np.asarray([nearest_idx], dtype=np.int64)
            else:
                # Out of the mesh domain → empty assignment yields an all-NaN
                # mean, which the missing-member pass converts to out_of_extent.
                result[cfg.station_id] = np.asarray([], dtype=np.int64)
        return result

    @staticmethod
    def _indicator(
        cell_indices: list[np.ndarray[Any, Any]],
    ) -> tuple[np.ndarray[Any, Any], sparse.csr_matrix]:
        # (cells, cell x station 0/1 matrix): `cells` is the union of every
        # station's cells, so a slab only ever gathers the cells that are used.
        cells = (
            np.unique(np.concatenate(cell_indices))
            if cell_indices
            else np.array([], dtype=np.int64)
        )
        rows = np.concatenate([np.searchsorted(cells, idx) for idx in cell_indices])
        cols = np.concatenate(
            [np.full(idx.size, pos) for pos, idx in enumerate(cell_indices)]
        )
        indicator = sparse.csr_matrix(
            (np.ones(rows.size), (rows, cols)),
            shape=(cells.size, len(cell_indices)),
        )
        return cells, indicator

    def _basin_means(
        self,
        da: xr.DataArray,
        cells: np.ndarray[Any, Any],
        indicator: sparse.csr_matrix,
        *,
        n_stations: int,
        n_members: int,
        has_member_dim: bool,
    ) -> np.ndarray[Any, Any]:
        # Unweighted mean over each station's cells, NaN skipped: the sum of the
        # finite values divided by their count, as two products with the
        # indicator matrix, in float64. One slab of valid_times is materialised
        # at a time, so peak memory does not grow with the forecast length.
        n_times = int(da.sizes["valid_time"])
        dims = ("valid_time", *(("member",) if has_member_dim else ()), "values")
        result = np.empty((n_stations, n_members, n_times), dtype=np.float64)
        for start in range(0, n_times, self._slab_steps):
            stop = min(start + self._slab_steps, n_times)
            slab = da.isel(valid_time=slice(start, stop), values=cells)
            data = np.asarray(slab.transpose(*dims).values, dtype=np.float64)
            data = data.reshape((stop - start) * n_members, cells.size)
            nan = np.isnan(data)
            total = np.where(nan, 0.0, data) @ indicator
            count = (~nan).astype(np.float64) @ indicator
            with np.errstate(invalid="ignore", divide="ignore"):
                mean = total / count
            result[:, :, start:stop] = mean.reshape(
                stop - start, n_members, n_stations
            ).transpose(2, 1, 0)
        return result

    @staticmethod
    def _station_frame(
        values_by_param: dict[str, np.ndarray[Any, Any]],
        member_ids: np.ndarray[Any, Any],
        valid_times: pl.Series,
    ) -> pl.DataFrame:
        # Rows ordered (parameter, member, valid_time).
        n_times = len(valid_times)
        frames = [
            pl.DataFrame(
                {
                    "valid_time": valid_times.gather(
                        np.tile(np.arange(n_times), member_ids.size)
                    ),
                    "parameter": pl.repeat(param, values.size, eager=True),
                    "member_id": np.repeat(member_ids, n_times),
                    "value": values.reshape(-1),
                },
                schema=_ROW_SCHEMA,
            )
            for param, values in values_by_param.items()
        ]
        return pl.concat(frames) if frames else pl.DataFrame(schema=_ROW_SCHEMA)
