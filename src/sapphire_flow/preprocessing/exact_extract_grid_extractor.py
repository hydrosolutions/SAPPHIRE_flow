from __future__ import annotations

import math
import time
from datetime import UTC
from typing import TYPE_CHECKING, Any, cast

import geopandas as gpd
import numpy as np
import pandas as pd
import polars as pl
import rioxarray  # type: ignore[import-untyped]  # noqa: F401
import structlog
from exactextract import exact_extract  # type: ignore[import-untyped]
from shapely.geometry import MultiPolygon, Polygon

from sapphire_flow.exceptions import ExtractionError
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.weather import BasinAverageForecast

if TYPE_CHECKING:
    import xarray as xr

    from sapphire_flow.types.basin import Basin
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.ids import StationId
    from sapphire_flow.types.station import StationWeatherSource
    from sapphire_flow.types.weather import ElevationBandForecast

log = structlog.get_logger(__name__)


def _to_utc_datetime(vt: Any) -> UtcDatetime:
    # ICON forecast valid_times are UTC by construction. The parsed MeteoSwiss
    # cube (``_parse_grib_files``) carries tz-NAIVE ``numpy.datetime64``, and
    # ``run_forecast_cycle_flow`` feeds that cube straight to the extractor with
    # no manual localization. Naive values (numpy.datetime64 or naive datetime)
    # are therefore localized to UTC (not shifted); tz-aware inputs are converted
    # to UTC unchanged. Both extractors share this helper.
    ts = pd.Timestamp(vt)
    if ts.tzinfo is None:
        ts = ts.tz_localize(UTC)
    return ensure_utc(ts.to_pydatetime())  # type: ignore[arg-type]


# Valid_times (bands) passed to one exact_extract call. exactextract computes the
# polygon coverage once per call, so a month of daily slices costs about one slice
# plus the cheap per-band sums; the cap bounds the memory of a long backfill range.
_DEFAULT_BAND_CHUNK = 31


class ExactExtractGridExtractor:
    def __init__(self, band_chunk: int = _DEFAULT_BAND_CHUNK) -> None:
        if band_chunk < 1:
            raise ValueError(f"band_chunk must be >= 1, got {band_chunk}")
        self._band_chunk = band_chunk

    def extract(
        self,
        grid: xr.Dataset,
        configs: list[StationWeatherSource],
        basins: dict[StationId, Basin],
        cycle_time: UtcDatetime,
        nwp_source: str,
    ) -> dict[StationId, BasinAverageForecast | ElevationBandForecast]:
        t0 = time.perf_counter()
        parameters = list(grid.data_vars)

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

        gdf = gpd.GeoDataFrame(
            {"station_id": [str(cfg.station_id) for cfg in valid_configs]},
            geometry=[basins[cfg.station_id].geometry for cfg in valid_configs],
            crs="EPSG:4326",
        )

        grid = grid.rio.set_spatial_dims(
            x_dim="longitude", y_dim="latitude"
        ).rio.write_crs("EPSG:4326")

        members: np.ndarray[Any, Any] = (
            grid["member"].values if "member" in grid.dims else np.array([0])
        )
        has_member_dim = "member" in grid.dims
        valid_times: np.ndarray[Any, Any] = grid["valid_time"].values

        # Pre-allocate per-station result lists
        rows_by_station: dict[StationId, list[dict[str, Any]]] = {
            cfg.station_id: [] for cfg in valid_configs
        }

        vt_utcs = [_to_utc_datetime(vt) for vt in valid_times]

        for param in parameters:
            for member_val in members:
                da_member = grid[param]
                if has_member_dim:
                    da_member = da_member.sel(member=member_val)  # type: ignore[reportUnknownMemberType]
                means = self._series_means(da_member, gdf)  # (polygon, valid_time)

                for t_pos, vt_utc in enumerate(vt_utcs):
                    for row_idx, cfg in enumerate(valid_configs):
                        rows_by_station[cfg.station_id].append(
                            {
                                "valid_time": vt_utc,
                                "parameter": param,
                                "member_id": int(member_val),
                                "value": float(means[row_idx, t_pos]),
                            }
                        )

        out_of_extent: list[str] = []
        for cfg in valid_configs:
            rows = rows_by_station[cfg.station_id]
            member_ids = {r["member_id"] for r in rows}
            missing_members: set[int] = {
                m
                for m in member_ids
                if all(math.isnan(r["value"]) for r in rows if r["member_id"] == m)
            }
            if missing_members and len(missing_members) == len(member_ids):
                out_of_extent.append(str(cfg.station_id))
                continue
            for m in sorted(missing_members):
                log.info(
                    "extraction.member_skipped",
                    polygon_id=str(cfg.station_id),
                    member_id=m,
                    cycle_time=str(cycle_time),
                )
            if missing_members:
                rows_by_station[cfg.station_id] = [
                    r for r in rows if r["member_id"] not in missing_members
                ]

        if out_of_extent:
            log.error(
                "extraction.polygon_outside_extent",
                polygon_ids=out_of_extent,
                cycle_time=str(cycle_time),
            )
            raise ExtractionError(f"polygon(s) outside grid extent: {out_of_extent}")

        output: dict[StationId, BasinAverageForecast | ElevationBandForecast] = {}
        for cfg in valid_configs:
            rows = rows_by_station[cfg.station_id]
            df = pl.DataFrame(
                rows,
                schema={
                    "valid_time": pl.Datetime("us", "UTC"),
                    "parameter": pl.Utf8,
                    "member_id": pl.Int64,
                    "value": pl.Float64,
                },
            )
            output[cfg.station_id] = BasinAverageForecast(
                nwp_source=nwp_source,
                cycle_time=cycle_time,
                values=df,
            )

        duration_ms = round((time.perf_counter() - t0) * 1000, 1)
        log.info(
            "extraction.completed",
            duration_ms=duration_ms,
            stations_extracted=len(output),
            stations_skipped=skipped,
        )
        return output

    def _series_means(
        self, da: xr.DataArray, polygons: gpd.GeoDataFrame
    ) -> np.ndarray[Any, Any]:
        # Polygon x valid_time means; valid_times go to exact_extract as bands,
        # at most `band_chunk` per call.
        da = da.transpose("valid_time", "latitude", "longitude")
        n_times = da.sizes["valid_time"]
        if n_times == 0:
            return np.empty((len(polygons), 0), dtype=np.float64)
        chunks = [
            self._band_means(
                da.isel(valid_time=slice(start, start + self._band_chunk)), polygons
            )
            for start in range(0, n_times, self._band_chunk)
        ]
        return np.concatenate(chunks, axis=1)

    @staticmethod
    def _band_means(
        bands: xr.DataArray, polygons: gpd.GeoDataFrame
    ) -> np.ndarray[Any, Any]:
        # One exact_extract call over (valid_time, latitude, longitude). exactextract
        # names the columns band_N_mean for several bands but plain "mean" for one,
        # so read them by position (band order = valid_time order). exactextract
        # also selects each band BY LABEL, which fails for tz-aware or duplicate
        # times, so the call sees plain positions.
        positions = np.arange(bands.sizes["valid_time"])
        extracted = cast(
            "pd.DataFrame",
            exact_extract(
                bands.assign_coords(valid_time=positions),  # type: ignore[reportUnknownMemberType]
                polygons,
                ops=["mean"],
                output="pandas",
            ),
        )
        means = extracted.to_numpy(dtype=np.float64)  # type: ignore[reportUnknownMemberType]
        expected = (len(polygons), bands.sizes["valid_time"])
        if means.shape != expected:
            raise ExtractionError(
                f"exact_extract returned shape {means.shape}, expected {expected} "
                f"(columns {list(extracted.columns)})"  # type: ignore[reportUnknownArgumentType]
            )
        return means
