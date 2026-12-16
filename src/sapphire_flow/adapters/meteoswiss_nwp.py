# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false
from __future__ import annotations

import hashlib
import importlib.resources
import shutil
import time
from dataclasses import dataclass
from datetime import timedelta
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Literal
from urllib.parse import urlparse

import httpx
import numpy as np
import structlog
import xarray as xr

from sapphire_flow.exceptions import (
    AdapterError,
    BudgetExceededError,
    DiskHardLimitError,
    DiskSoftLimitError,
    NoCycleAvailableError,
)
from sapphire_flow.types.datetime import ensure_utc
from sapphire_flow.types.weather import GriddedForecast

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.ids import StationId
    from sapphire_flow.types.station import StationWeatherSource
    from sapphire_flow.types.weather import WeatherForecastResult

log = structlog.get_logger(__name__)

_MIN_ENSEMBLE_MEMBERS = 20

# ICON-CH2-EPS cycles publish every 6 h per the MeteoSwiss collection
# description (Plan 067 T1.b, D7). The old 3-hourly tuple caused
# _snap_to_cycle to snap to phantom slots (e.g. 21:00Z), burning a
# fallback step before reaching a real cycle.
_CYCLE_HOURS: tuple[int, ...] = (0, 6, 12, 18)
_CYCLE_INTERVAL_HOURS: int = 6

# Three-column: (STAC item-ID token, cfgrib shortName, typeOfLevel).
# Column 0 drives the STAC allowlist (client-side substring match on `-{token}-`).
# Columns 1-2 drive cfgrib `filter_by_keys` in `_parse_grib_files`.
# v0 minimum: 2 variables. Additional variables are one row each when a downstream
# model requires them (see project_nwp_v0_variable_allowlist memory):
#   ("h_snow", "sd", "surface"),
#   ("td_2m", "td_2m", "heightAboveGround"),
#   ("u_10m", "u_10m", "heightAboveGround"),
#   ("v_10m", "v_10m", "heightAboveGround"),
PARAM_GROUPS: list[tuple[str, str, str]] = [
    ("tot_prec", "tp", "surface"),
    # ICON-CH2-EPS 2-m temperature: WMO shortName is `2t`, cfgrib exposes
    # the data variable as `t2m` (CF convention). MeteoSwiss labels the
    # STAC item id with `-t_2m-` — that token lives in column 0.
    ("t_2m", "2t", "heightAboveGround"),
]

_DEFAULT_MAX_DOWNLOAD_BYTES: int = 4 * 1024 * 1024 * 1024  # 4 GB
_ASSET_SIZE_ESTIMATE_BYTES: int = 2 * 1024 * 1024  # 2 MB fallback

# Runaway guard, NOT an operating limit. `_DEFAULT_MAX_DOWNLOAD_BYTES` above
# is the cost bound, but it is an ESTIMATE — accumulated from the STAC `size`
# field, falling back to `_ASSET_SIZE_ESTIMATE_BYTES` when absent — and is
# never reconciled against bytes actually downloaded (Plan 221 D2), so it
# cannot be relied on to catch a runaway on its own. This constant exists to
# stop unbounded downloads (e.g. a pagination or filter bug) if the byte
# estimate is wrong. Real ICON-CH2-EPS cycles were observed at 484-501
# allowlisted files as of 2026-08-31 (Plan 221); a fixed 500 tripped on the
# 501-file cycles, aborting those forecast cycles with zero forecasts
# written. Raised to 2000 — deliberate headroom, ~4x the observed working
# range, so it will not trip on a healthy cycle while still catching a
# genuine runaway. The value is NOT derived from the observed maximum
# (Plan 221 D3, guarding against Plan 213's mistake): the 484-vs-501 gap is
# unexplained, so the true ceiling is unknown.
_MAX_FILE_COUNT: int = 2000
_GRIB_MAGIC: bytes = b"GRIB"

# Plan 237 T1: the requested-window horizon and step cadence, factored out
# of the inline `timedelta(hours=120)` in `_fetch_grib_files` so the
# completeness assertion in `_parse_grib_files` can derive the expected
# `valid_time` set from the SAME window rather than a hardcoded step count.
# 121 (0..120 inclusive at 1 h cadence) is the empirical file count from
# three healthy 484-file cycles (Plan 237 measured evidence) -- a
# consequence of these two constants, never hardcoded directly.
_FORECAST_HORIZON_HOURS: int = 120
_FORECAST_STEP_HOURS: int = 1

# Pagination cap for _fetch_grib_files's 120 h-window walk.
# Plan 067 T1.f measured 552 pages for the 4-cycle overlap at MeteoSwiss's
# 24 h retention and set the cap at 800 (552 * ~1.5). Plan 140 T1
# re-benchmarked the live catalog on 2026-07-22: 861 pages / 86,072 items —
# still exactly 4 cycles / 24 h retention, but items-per-cycle grew +56 %
# (more variables/members/timesteps per cycle, not more cycles). 861 > 800
# by ~7 % was the entire 2026-07-21/22 production outage (`nwp.fetch_failed
# error='STAC pagination exceeded 800 pages'`). Plan 140 T2 raises the cap to
# 1500 (861 * ~1.7) for headroom against continued per-cycle growth.
# Server-side narrowing (CQL filter=forecast:reference_datetime=...) is NOT
# supported by MeteoSwiss (T1.e), so we always walk the full window.
# Raising this cap requires re-benchmarking pages observed at implementation
# time. See _PAGINATION_WARNING_THRESHOLD below for the early-warning log.
_MAX_PAGINATION_PAGES: int = 1500

# Plan 140 T2: emit a WARNING once a fetch's page count reaches ~80% of the
# cap, so the next breach shows up as a trend (in logs/alerts) well before
# it becomes a silent outage, rather than only failing loudly at the cap.
_PAGINATION_WARNING_THRESHOLD: int = int(_MAX_PAGINATION_PAGES * 0.8)

# Probe pagination cap: the availability probe walks up to this many pages
# to defeat MeteoSwiss's ref_dt-ascending item ordering (Phase 1 H-B).
# Newer cycles' step-0 items only surface after older cycles' items are
# exhausted, which at 100/page can be 40+ pages deep. 50 is a safe cap
# that keeps probe latency under ~10 s.
_MAX_PROBE_PAGES: int = 50

# Plan 105 D2 — disk-guard thresholds (single source of truth; referenced by
# both the adapter ctor and _WeatherForecastAdapterConfig in run_forecast_cycle.py).
DEFAULT_DISK_GUARD_SCRATCH_SOFT_GB: float = 1.5
DEFAULT_DISK_GUARD_SCRATCH_HARD_GB: float = 0.5
DEFAULT_DISK_GUARD_ARCHIVE_SOFT_GB: float = 8.0
DEFAULT_DISK_GUARD_ARCHIVE_HARD_GB: float = 3.0


def disk_free_gb(path: Path) -> float | None:
    """Return free gigabytes on the mount hosting *path*, or None on OSError.

    Callers treat None as "unknown / healthy" (fail-open) so a missing or
    unmounted path does not abort the fetch.
    """
    try:
        usage = shutil.disk_usage(path)
        return usage.free / (1024**3)
    except OSError as exc:
        log.warning("nwp.disk_check_probe_failed", path=str(path), error=str(exc))
        return None


@dataclass(frozen=True, kw_only=True, slots=True)
class CycleResolution:
    """Outcome of resolving the operational NWP cycle.

    ``fallback_used`` is True iff the adapter had to walk back >=1 cycle step
    from the snapped slot to find an adequate cycle. The forecast cycle threads
    this into ``NwpCycleSource.FALLBACK`` provenance.

    ``fallback_reason`` (Plan 090 D3) records WHY the walk-back happened when
    ``fallback_used`` is True: ``"too_recent"`` (the snapped cycle was younger
    than the configured delivery delay — likely still incompletely published) or
    ``"not_published"`` (no matching STAC items yet). ``None`` when no walk-back
    occurred.
    """

    cycle_time: UtcDatetime
    fallback_used: bool
    fallback_reason: str | None = None


def _is_grib_asset(asset_key: str, asset: dict[str, object]) -> bool:
    media_type = str(asset.get("type", ""))
    href = str(asset.get("href", ""))
    href_path = urlparse(href).path
    return (
        media_type in ("application/x-grib2", "application/grib")
        or href_path.endswith(".grib2")
        or asset_key.endswith(".grib2")
    )


def _verify_grib_magic(path: Path) -> None:
    with path.open("rb") as f:
        head = f.read(4)
    if head != _GRIB_MAGIC:
        log.error("nwp.download_truncated", path=str(path), head=head.hex())
        raise AdapterError(f"truncated or non-GRIB2 download: {path}")


def _deaccumulate_precipitation(ds: xr.Dataset) -> xr.Dataset:
    ds["precipitation"] = (
        ds["tp"].pad({"valid_time": (1, 0)}, constant_values=0).diff("valid_time")
    )
    ds = ds.drop_vars(["tp"])
    return ds


def _convert_units(ds: xr.Dataset) -> xr.Dataset:
    # cfgrib exposes 2-m temperature as data var `t2m` (CF convention), not
    # `t_2m` — the latter is only the MeteoSwiss STAC item-id token.
    if "t2m" in ds:
        ds["temperature"] = ds["t2m"] - 273.15
        ds = ds.drop_vars(["t2m"])
    if "sd" in ds:
        ds["snow_depth"] = ds["sd"] * 100
        ds = ds.drop_vars(["sd"])
    if "relhum_2m" in ds:
        ds["humidity"] = ds["relhum_2m"]
        ds = ds.drop_vars(["relhum_2m"])
    return ds


def _compute_wind_speed(ds: xr.Dataset) -> xr.Dataset:
    if "u_10m" in ds and "v_10m" in ds:
        ds["wind_speed"] = np.sqrt(ds["u_10m"] ** 2 + ds["v_10m"] ** 2)
        ds = ds.drop_vars(["u_10m", "v_10m"])
    return ds


# Plan 087: the ICON-CH2-EPS mesh coordinates ship as a static package asset
# (derived once from the OGD horizontal-constants GRIB; mesh is fixed across
# cycles). The runtime never reads GRIB/ecCodes for coords — only np.load. Cell
# ordering matches the forecast `values` dim by construction, guaranteed by
# uuidOfHGrid (pinned at regeneration; cfgrib drops the UUID at runtime).
_GRID_ASSET_PACKAGE = "sapphire_flow.data"
_GRID_ASSET_NAME = "icon_ch2_eps_grid.npz"


@lru_cache(maxsize=1)
def _load_mesh_coords() -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    asset = importlib.resources.files(_GRID_ASSET_PACKAGE) / _GRID_ASSET_NAME
    with importlib.resources.as_file(asset) as path, np.load(path) as data:
        return (
            data["tlat"].astype(np.float64),
            data["tlon"].astype(np.float64),
            data["h"].astype(np.float64),
        )


def _attach_mesh_coords(ds: xr.Dataset) -> xr.Dataset:
    """Attach per-cell latitude/longitude (+orography) on the unstructured mesh.

    ICON-CH2-EPS parses to dims ``(valid_time, member, values)`` with NO
    latitude/longitude dim (Plan 087 D1). Attach the static per-cell coords on
    ``values``, normalising longitude to ``[-180, 180]`` (a verified no-op — the
    asset's tlon is already on that range — kept as a defensive guard). On a
    regular-grid cube (no ``values`` dim) this is a no-op.
    """
    if "values" not in ds.dims:
        return ds
    tlat, tlon, h = _load_mesh_coords()
    expected = ds.sizes["values"]
    if len(tlat) != expected:
        raise AdapterError(
            f"mesh-coord length {len(tlat)} != cube values dim {expected}; "
            "the static ICON grid asset does not match the parsed forecast mesh"
        )
    longitude = ((tlon + 180.0) % 360.0) - 180.0
    return ds.assign_coords(
        latitude=("values", tlat),
        longitude=("values", longitude),
        orography=("values", h),
    )


def convert_raw_dataset(ds: xr.Dataset) -> xr.Dataset:
    if "tp" in ds:
        ds = _deaccumulate_precipitation(ds)
    ds = _convert_units(ds)
    ds = _compute_wind_speed(ds)
    if "number" in ds.dims:
        ds = ds.rename({"number": "member"})
    ds = _attach_mesh_coords(ds)
    return ds


def _normalise_number_dim(ds: xr.Dataset) -> xr.Dataset:
    """Ensure ``number`` is a 1-D dim (not a scalar coord).

    MeteoSwiss ICON-CH2-EPS publishes one file per GRIB message.
    Ctrl files expose ``number`` as a *scalar* coord (value 0). Perturb
    files expose ``number`` as a 1-D dim (length 20, values 1..20).
    For uniform concatenation we promote scalars to size-1 dims.
    """
    if "number" not in ds.coords:
        return ds
    if "number" in ds.dims:
        return ds
    # Scalar coord → promote to size-1 `number` dim.
    return ds.expand_dims("number")


def _combine_cfgrib_datasets(per_file: list[xr.Dataset]) -> xr.Dataset:
    """Combine per-file cfgrib datasets into a ``(number, valid_time, …)`` dataset.

    Each input dataset is one MeteoSwiss ICON-CH2-EPS GRIB message. Ctrl
    files have a scalar ``number`` coord; perturb files already carry a
    1-D ``number`` dim with 20 members. We normalise each file to a 1-D
    ``number`` dim, group by ``valid_time`` (which is scalar per file),
    concat each group along ``number``, then concat those groups along
    ``valid_time`` in monotonic order.

    The ensemble-member dim stays as ``number`` (cfgrib's ECMWF
    convention); downstream ``convert_raw_dataset`` renames it to
    ``member`` to match the extractor's expectation.
    """
    normalised = [_normalise_number_dim(d) for d in per_file]

    # valid_time scalars come from xarray's `.item()`, which is typed Any;
    # they are chronologically sortable timestamps at runtime.
    by_valid_time: dict[Any, list[xr.Dataset]] = {}
    for d in normalised:
        vt = d.coords["valid_time"].values.item()
        by_valid_time.setdefault(vt, []).append(d)

    per_time: list[xr.Dataset] = []
    for vt in sorted(by_valid_time.keys()):
        group = by_valid_time[vt]
        if len(group) == 1:
            combined = group[0]
        else:
            # Sort by first member value so the concat produces a monotonic
            # `number` axis (ctrl=0, perturb=1..20). Drop the scalar
            # `valid_time` / `step` / `time` coords from each file first:
            # they are identical across the group (we just grouped by
            # valid_time) and xr.concat would otherwise broadcast them into
            # 1-D coords indexed by `number`, which blocks the subsequent
            # `expand_dims("valid_time")`.
            scalar_drop = [
                c for c in ("valid_time", "step", "time") if c in group[0].coords
            ]
            # Preserve dtype-correct DataArrays (timedelta64 for `step`,
            # datetime64 for `valid_time`/`time`). Using `.values.item()`
            # would collapse timedelta64 to int, which later confuses
            # xarray's dtype promotion.
            shared_coords = {c: group[0].coords[c] for c in scalar_drop}
            stripped = [d.drop_vars(scalar_drop) for d in group]
            stripped_sorted = sorted(
                stripped, key=lambda d: int(d.coords["number"].values[0])
            )
            combined = xr.concat(
                stripped_sorted,
                dim="number",
                coords="all",
                compat="override",
                data_vars="all",
                join="outer",
            )
            # Re-attach the shared scalar coords.
            combined = combined.assign_coords(shared_coords)
        # Promote `valid_time` from a scalar coord to a size-1 dim so the
        # outer concat can extend along it without colliding with the
        # existing coord name.
        if "valid_time" not in combined.dims:
            combined = combined.expand_dims("valid_time")
        per_time.append(combined)

    if len(per_time) == 1:
        return per_time[0]

    return xr.concat(
        per_time,
        dim="valid_time",
        coords="all",
        compat="override",
        data_vars="all",
        join="outer",
    )


def _expected_valid_times(
    cycle_time: UtcDatetime, window_end: UtcDatetime
) -> list[np.datetime64]:
    """Hourly-cadence `valid_time`s spanning `[cycle_time, window_end]`.

    Derived from the REQUESTED window (Plan 237 T1) -- 121 steps at 120 h is
    the empirical consequence of `_FORECAST_HORIZON_HOURS`/
    `_FORECAST_STEP_HOURS`, never a hardcoded count here.
    """
    total_hours = round((window_end - cycle_time).total_seconds() / 3600)
    base = np.datetime64(cycle_time.replace(tzinfo=None), "ns")
    return [
        base + np.timedelta64(h, "h")
        for h in range(0, total_hours + 1, _FORECAST_STEP_HOURS)
    ]


def _assert_cycle_complete(
    ds: xr.Dataset,
    expected_valid_times: Sequence[np.datetime64],
    expected_members: Sequence[int],
) -> None:
    """Fail loudly rather than silently store a NaN-filled partial cycle
    (Plan 237 T1 -- "Why de-duplication ALONE makes things worse").

    Two mandatory checks:
    (i) the observed `valid_time` set equals the expected set implied by
        the requested window -- names the missing steps.
    (ii) within every PRESENT `valid_time`, no `(parameter, member)` cell
         may be wholly NaN -- names the missing members/times.
    (ii) is not optional: `_combine_cfgrib_datasets` concatenates with
    `join="outer"`, so a step missing only `ctrl` or only `perturb` still
    satisfies (i) (the OTHER variant supplied that `valid_time`) while the
    absent members are NaN-filled, not dropped -- the observed production
    shape (Plan 237: 09-02T18 and 09-03T18 duplicates were `perturb`-only).
    """
    observed = {
        np.datetime64(v, "ns") for v in np.atleast_1d(ds.coords["valid_time"].values)
    }
    expected = set(expected_valid_times)
    missing_times = sorted(expected - observed)
    if missing_times:
        raise AdapterError(
            "NWP cycle incomplete: missing valid_time step(s) "
            f"{[str(t) for t in missing_times]} "
            f"(expected {len(expected)} steps, found {len(observed)})"
        )

    # (iii) EXPECTED members must be present in the coordinate. The NaN scan
    # below inspects only members that made it into the coordinate, so a member
    # absent from EVERY file at EVERY step (e.g. ctrl/member 0 never fetched)
    # would never be examined.
    observed_members = (
        {int(m) for m in np.atleast_1d(ds.coords["member"].values)}
        if "member" in ds.coords
        else set()
    )
    missing_members = sorted(set(int(m) for m in expected_members) - observed_members)
    if missing_members:
        raise AdapterError(
            "NWP cycle incomplete: ensemble member(s) absent from the combined "
            f"dataset: {missing_members} "
            f"(expected {len(expected_members)}, found {len(observed_members)})"
        )

    # (iv) unexpected extra times are also a contract breach -- (i) asserted set
    # equality, so report a superset rather than silently tolerating it.
    unexpected_times = sorted(observed - expected)
    if unexpected_times:
        raise AdapterError(
            "NWP cycle malformed: unexpected valid_time step(s) "
            f"{[str(t) for t in unexpected_times]} not in the requested window"
        )

    spatial_dims = tuple(d for d in ds.dims if d not in ("member", "valid_time"))
    for var_name, da in ds.data_vars.items():
        if "member" not in da.dims or "valid_time" not in da.dims:
            continue
        reduce_dims = tuple(d for d in spatial_dims if d in da.dims)
        collapsed = da.isnull().all(dim=reduce_dims) if reduce_dims else da.isnull()
        all_nan = collapsed.transpose("valid_time", "member")
        if bool(all_nan.any()):
            times = all_nan.coords["valid_time"].values
            members = all_nan.coords["member"].values
            missing_cells = sorted(
                f"valid_time={times[i]} member={members[j]}"
                for i, j in np.argwhere(all_nan.values)
            )
            raise AdapterError(
                f"NWP cycle incomplete: {var_name!r} is wholly missing for "
                f"{len(missing_cells)} (valid_time, member) cell(s) after "
                f"outer-join alignment, e.g. {missing_cells[:10]}"
            )


class MeteoSwissNwpAdapter:
    """ICON-CH2-EPS adapter.

    Caller contract: `http_client` must carry an explicit timeout, e.g.
    ``httpx.Client(timeout=httpx.Timeout(
        connect=10.0, read=300.0, write=None, pool=5.0))``.
    """

    NWP_SOURCE: ClassVar[str] = "icon_ch2_eps"

    PARAM_GROUPS: ClassVar[list[tuple[str, str, str]]] = PARAM_GROUPS

    def __init__(
        self,
        *,
        stac_base_url: str,
        stac_collection: str,
        scratch_path: Path,
        http_client: httpx.Client,
        max_download_bytes: int = _DEFAULT_MAX_DOWNLOAD_BYTES,
        cleanup_scratch_on_fetch: bool = True,
        max_fallback_steps: int = 2,
        max_files: int | None = None,
        cycle_min_age_minutes: int = 0,
        disk_guard_enabled: bool = True,
        disk_guard_scratch_soft_gb: float = DEFAULT_DISK_GUARD_SCRATCH_SOFT_GB,
        disk_guard_scratch_hard_gb: float = DEFAULT_DISK_GUARD_SCRATCH_HARD_GB,
        disk_guard_archive_soft_gb: float = DEFAULT_DISK_GUARD_ARCHIVE_SOFT_GB,
        disk_guard_archive_hard_gb: float = DEFAULT_DISK_GUARD_ARCHIVE_HARD_GB,
        nwp_grid_archive_path: Path | None = None,
    ) -> None:
        # Plan 067 D2: max_fallback_steps is derived by the caller from
        # ``DeploymentConfig.nwp_max_fallback_age_hours`` as
        # ``math.ceil(age / 6.0)`` (ICON-CH2-EPS publishes every 6 h; see
        # Plan 067 T1.b). Default of 2 matches the default
        # ``nwp_max_fallback_age_hours=12.0`` policy (12 / 6 = 2) and exists
        # only for test convenience — production callers must pass the derived
        # value explicitly.
        #
        # max_files: Optional hard cap on the number of GRIB files fetched per
        #     cycle. When the cap is reached, the adapter stops iterating STAC
        #     pages gracefully and returns whatever has been downloaded; it
        #     does NOT raise. Distinct from max_download_bytes, which is a
        #     safety cap that raises BudgetExceededError on overflow.
        #
        #     Default None = unlimited (production behaviour). Set in tests or
        #     scope-limited deployments (e.g., smoke tests, sampled runs).
        self._stac_base_url = stac_base_url.rstrip("/")
        self._stac_collection = stac_collection
        self._scratch_path = scratch_path
        self._http_client = http_client
        self._max_download_bytes = max_download_bytes
        self._cleanup_scratch_on_fetch = cleanup_scratch_on_fetch
        self._max_fallback_steps = max_fallback_steps
        self._max_files = max_files
        # Plan 090 D2c/D4: age-delay selection gate. A snapped cycle younger than
        # this (now - cycle_time) is treated as not-yet-adequately-published and
        # skipped (walk back one 6 h slot), preferring a complete older cycle over
        # a freshly-published incomplete one. 0 = disabled (test-convenience
        # default); production threads DeploymentConfig.nwp_cycle_min_age_minutes.
        self._cycle_min_age_minutes = cycle_min_age_minutes
        # Plan 105 D1/D2: operational disk-hygiene guard.
        # disk_guard_enabled=False in the recording tool and all pre-existing
        # test helpers so the D1 stale sweep + D2 pre-fetch tripwire do not
        # fire in those paths.
        self._disk_guard_enabled = disk_guard_enabled
        self._disk_guard_scratch_soft_gb = disk_guard_scratch_soft_gb
        self._disk_guard_scratch_hard_gb = disk_guard_scratch_hard_gb
        self._disk_guard_archive_soft_gb = disk_guard_archive_soft_gb
        self._disk_guard_archive_hard_gb = disk_guard_archive_hard_gb
        self._nwp_grid_archive_path = nwp_grid_archive_path

    @property
    def max_fallback_steps(self) -> int:
        return self._max_fallback_steps

    def _check_disk_space(self) -> None:
        """Plan 105 D2 — check free disk on scratch + archive mounts.

        Probes ALL configured mounts, collects their breach tiers, then raises
        DiskHardLimitError if ANY mount is below its hard threshold, else
        DiskSoftLimitError if ANY mount is below its soft threshold.  Hard
        always wins over soft regardless of probe order.

        Fail-open on OSError (missing / not-yet-mounted path).
        """
        mounts: list[tuple[Path, float, float, Literal["scratch", "nwp_archive"]]] = [
            (
                self._scratch_path,
                self._disk_guard_scratch_soft_gb,
                self._disk_guard_scratch_hard_gb,
                "scratch",
            ),
        ]
        if self._nwp_grid_archive_path is None:
            log.warning(
                "nwp.disk_check_archive_skipped", reason="archive_path_not_configured"
            )
        else:
            mounts.append(
                (
                    self._nwp_grid_archive_path,
                    self._disk_guard_archive_soft_gb,
                    self._disk_guard_archive_hard_gb,
                    "nwp_archive",
                )
            )

        # Collect the first hard/soft breach across all mounts before raising
        # so that a hard breach on any mount is not masked by a soft breach on
        # a mount probed earlier.
        first_hard: DiskHardLimitError | None = None
        first_soft: DiskSoftLimitError | None = None
        for path, soft_gb, hard_gb, subject in mounts:
            err = self._probe_mount(
                path=path,
                soft_gb=soft_gb,
                hard_gb=hard_gb,
                subject=subject,
            )
            if isinstance(err, DiskHardLimitError) and first_hard is None:
                first_hard = err
            elif isinstance(err, DiskSoftLimitError) and first_soft is None:
                first_soft = err

        if first_hard is not None:
            raise first_hard
        if first_soft is not None:
            raise first_soft

    def _probe_mount(
        self,
        *,
        path: Path,
        soft_gb: float,
        hard_gb: float,
        subject: Literal["scratch", "nwp_archive"],
    ) -> DiskHardLimitError | DiskSoftLimitError | None:
        """Return a breach error for *path*, or None if healthy / unreachable."""
        free = disk_free_gb(path)
        if free is None:
            # Probe failed (e.g. mount not yet created); fail-open.
            return None
        if free < hard_gb:
            return DiskHardLimitError(
                f"Disk {subject} hard limit: {free:.2f} GB free "
                f"< {hard_gb} GB threshold",
                path=str(path),
                free_gb=free,
                threshold_gb=hard_gb,
                subject=subject,
            )
        if free < soft_gb:
            return DiskSoftLimitError(
                f"Disk {subject} soft limit: {free:.2f} GB free "
                f"< {soft_gb} GB threshold",
                path=str(path),
                free_gb=free,
                threshold_gb=soft_gb,
                subject=subject,
            )
        return None

    def resolve_cycle(self, now_utc: UtcDatetime) -> CycleResolution:
        if now_utc.tzinfo is None:
            raise ValueError(f"resolve_cycle requires tz-aware input, got {now_utc!r}")
        snapped = self._snap_to_cycle(now_utc)
        candidate = snapped
        # Plan 090 D3: the reason for the FIRST walk-back away from the snapped
        # slot — surfaced on the returned CycleResolution so "fallback" doesn't
        # hide WHY (too-recent/incomplete vs not-yet-published).
        first_reason: str | None = None
        for step in range(self._max_fallback_steps + 1):
            age_minutes = (now_utc - candidate).total_seconds() / 60.0
            if age_minutes < self._cycle_min_age_minutes:
                # Plan 090 D2c/D4: too recent → likely incompletely published.
                # Skip WITHOUT probing STAC and walk back to the next older slot.
                if first_reason is None:
                    first_reason = "too_recent"
                log.info(
                    "nwp.cycle_too_recent",
                    candidate_cycle=candidate.isoformat(),
                    age_minutes=round(age_minutes, 1),
                    min_age_minutes=self._cycle_min_age_minutes,
                )
            elif self._cycle_is_published(candidate):
                if step > 0:
                    log.warning(
                        "nwp.cycle_fallback_used",
                        snapped_cycle=snapped.isoformat(),
                        resolved_cycle=candidate.isoformat(),
                        fallback_steps=step,
                        fallback_reason=first_reason,
                    )
                return CycleResolution(
                    cycle_time=candidate,
                    fallback_used=step > 0,
                    fallback_reason=first_reason if step > 0 else None,
                )
            else:
                if first_reason is None:
                    first_reason = "not_published"
                log.info(
                    "nwp.cycle_not_published",
                    candidate_cycle=candidate.isoformat(),
                )
            candidate = ensure_utc(candidate - timedelta(hours=_CYCLE_INTERVAL_HOURS))
        raise NoCycleAvailableError(
            f"No cycle available within {self._max_fallback_steps} fallback steps "
            f"from {snapped.isoformat()}"
        )

    def resolve_cycle_time(self, now_utc: UtcDatetime) -> UtcDatetime:
        return self.resolve_cycle(now_utc).cycle_time

    @staticmethod
    def _snap_to_cycle(now_utc: UtcDatetime) -> UtcDatetime:
        cycle_hour = max(h for h in _CYCLE_HOURS if h <= now_utc.hour)
        return ensure_utc(
            now_utc.replace(hour=cycle_hour, minute=0, second=0, microsecond=0)
        )

    def _cycle_is_published(self, cycle: UtcDatetime) -> bool:
        # T2a (Plan 067, revised 2026-04-23 post-Sprint-1.3 finding):
        # property-based match on forecast:reference_datetime, paginated up
        # to _MAX_PROBE_PAGES. The property check alone is NOT sufficient
        # — MeteoSwiss sorts items ref_dt-ascending so newer cycles' items
        # don't land on page 1; single-page check was returning False for
        # published cycles. Walk the rel=next chain until we see the target
        # ref_dt or exhaust the cap.
        cycle_iso = cycle.strftime("%Y-%m-%dT%H:%M:%SZ")
        url: str | None = (
            f"{self._stac_base_url}/collections/{self._stac_collection}/items"
            f"?datetime={cycle_iso}&limit=100"
        )
        pages_walked = 0
        while url and pages_walked < _MAX_PROBE_PAGES:
            pages_walked += 1
            try:
                resp = self._http_client.get(url)
                resp.raise_for_status()
            except Exception as exc:
                raise AdapterError(f"STAC availability probe failed: {exc}") from exc
            data = resp.json()
            features = data.get("features", [])
            if any(
                f.get("properties", {}).get("forecast:reference_datetime") == cycle_iso
                for f in features
            ):
                return True
            next_links = [
                link["href"]
                for link in data.get("links", [])
                if link.get("rel") == "next"
            ]
            url = next_links[0] if next_links else None
        return False

    def fetch_forecasts(
        self,
        station_configs: list[StationWeatherSource],  # noqa: ARG002
        cycle_time: UtcDatetime,
    ) -> GriddedForecast | dict[StationId, WeatherForecastResult]:
        resolution = self.resolve_cycle(cycle_time)
        resolved_cycle = resolution.cycle_time
        log.info(
            "nwp.cycle_resolved",
            requested_cycle=cycle_time.isoformat(),
            resolved_cycle=resolved_cycle.isoformat(),
            fallback_used=resolution.fallback_used,
        )
        log.info(
            "nwp.fetch_started",
            nwp_source=self.NWP_SOURCE,
            cycle_time=resolved_cycle.isoformat(),
        )
        t0 = time.perf_counter()
        scratch_dir = self._scratch_path / resolved_cycle.strftime("%Y%m%dT%H%M")

        # Plan 105 D1 — stale-cycle sweep: remove every child DIRECTORY of
        # scratch_path that is NOT the active scratch_dir. Runs BEFORE the disk
        # tripwire so accumulated leftovers from previous cycles are freed first,
        # preventing a permanent self-defeating block on the exact clog the sweep
        # heals. Gated on disk_guard_enabled (same as the tripwire) — the
        # recording tool and pre-existing tests disable both together.
        # Safe because forecast-cycle is concurrency_limit=1 — only one fetch
        # touches scratch at a time. If v0b ever parallelises the forecast-cycle,
        # revisit this assumption.
        # Plan 805 A5d — when cleanup_scratch_on_fetch is on, _fetch_grib_files
        # deletes the active scratch_dir right after the tripwire, so the sweep
        # removes it too: otherwise a same-cycle re-run (daily run, then shadow
        # run) is measured with its own soon-to-be-deleted GRIBs counted as used
        # and the soft limit skips a fetch that would have had the space.
        if self._disk_guard_enabled:
            # Ensure scratch_path exists before iterdir().
            self._scratch_path.mkdir(parents=True, exist_ok=True)
            sweep_active = self._cleanup_scratch_on_fetch
            for child in self._scratch_path.iterdir():
                if child.is_dir() and (sweep_active or child != scratch_dir):
                    shutil.rmtree(child, ignore_errors=True)

        # Plan 105 D2 — pre-fetch disk tripwire. Runs AFTER the stale sweep
        # (above) so freed space is reflected in the probe. Inserted AFTER
        # resolve_cycle (so a no-published-cycle run raises NoCycleAvailableError
        # first and does NOT emit a misleading DISK_USAGE record) and OUTSIDE
        # the try below (so DiskSoftLimitError / DiskHardLimitError are NOT
        # swallowed by the broad `except Exception` at the bottom).
        if self._disk_guard_enabled:
            self._check_disk_space()

        # Plan 105 D1 — centralized failure cleanup: wrap BOTH _fetch_grib_files
        # AND _parse_grib_files so any raise removes the active scratch_dir.
        # Cleanup runs on ANY exception (including AdapterError / BudgetExceededError)
        # regardless of disk_guard_enabled — a failed fetch has no files worth
        # keeping and the tmpfs accumulation invariant must hold unconditionally.
        # On SUCCESS nothing is removed (record_fixtures needs the downloaded GRIBs).
        try:
            grib_files = self._fetch_grib_files(resolved_cycle, scratch_dir)
            ds = self._parse_grib_files(
                grib_files,
                cycle_time=resolved_cycle,
                window_end=resolved_cycle + timedelta(hours=_FORECAST_HORIZON_HOURS),
            )
            duration_ms = int((time.perf_counter() - t0) * 1000)
            log.info(
                "nwp.fetch_completed",
                duration_ms=duration_ms,
                file_count=len(grib_files),
                total_bytes=sum(f.stat().st_size for f in grib_files),
            )
            return GriddedForecast(
                nwp_source=self.NWP_SOURCE,
                cycle_time=resolved_cycle,
                values=ds,
                fallback_used=resolution.fallback_used,
            )
        except AdapterError:
            shutil.rmtree(scratch_dir, ignore_errors=True)
            raise
        except Exception as exc:
            shutil.rmtree(scratch_dir, ignore_errors=True)
            log.warning("nwp.fetch_failed", error=str(exc))
            raise AdapterError(f"NWP fetch failed: {exc}") from exc

    def _fetch_grib_files(
        self, cycle_time: UtcDatetime, scratch_dir: Path | None = None
    ) -> list[Path]:
        # scratch_dir is normally computed and passed in by fetch_forecasts so
        # that the stale sweep and failure cleanup are centralised there (Plan 105
        # BLOCKER 1/2). When called directly (e.g. in legacy unit tests) it
        # falls back to computing the default per-cycle subdirectory.
        if scratch_dir is None:
            scratch_dir = self._scratch_path / cycle_time.strftime("%Y%m%dT%H%M")
        if self._cleanup_scratch_on_fetch:
            shutil.rmtree(scratch_dir, ignore_errors=True)
        scratch_dir.mkdir(parents=True, exist_ok=True)

        walk_t0 = time.perf_counter()
        target_ref_dt = cycle_time.strftime("%Y-%m-%dT%H:%M:%SZ")
        allow_tokens: list[str] = [row[0] for row in self.PARAM_GROUPS]

        window_end = cycle_time + timedelta(hours=_FORECAST_HORIZON_HOURS)
        datetime_q = f"{cycle_time:%Y-%m-%dT%H:%M:%SZ}/{window_end:%Y-%m-%dT%H:%M:%SZ}"
        url: str = (
            f"{self._stac_base_url}/collections/{self._stac_collection}/items"
            f"?datetime={datetime_q}&limit=100"
        )

        # T4b (Plan 067): server-side variable-name CQL filter
        # (e.g. filter=id LIKE '%-t_2m-%') would reduce per-cycle item count ~20x
        # (2 allowlisted variables vs ~40 total) but MeteoSwiss does not advertise
        # CQL-2 conformance and silently ignores filter= on /items (Phase 1 T1.e).
        # Allowlist stays client-side (see _is_grib_asset at line ~58 and
        # PARAM_GROUPS at line ~47). No behaviour change; this comment is the
        # T4b deliverable.
        grib_files: list[Path] = []
        accumulated_bytes = 0
        page_count = 0
        # Plan 237 T1 part 1: de-duplicate on the asset's collision-safe
        # identity (`netloc` + `path`, query stripped) -- NOT the raw signed
        # `href` (its query carries a per-request signature), the basename
        # (two different assets could share one), or the asset key
        # (cross-item uniqueness is never enforced). A duplicated STAC
        # listing must not enter the parse twice (see "Why de-duplication
        # ALONE makes things worse" -- this alone does not make the cycle
        # safe; `_assert_cycle_complete` in `_parse_grib_files` is the other
        # half). First-seen order preserved by only ever appending.
        seen_asset_identities: set[tuple[str, str]] = set()
        dropped_duplicate_labels: list[str] = []
        # Count of items whose forecast:reference_datetime matched the
        # target cycle (before the variable allowlist filter) — the
        # observability signal for how big this cycle's slice of the
        # 120 h window is (Plan 140 T2).
        matched_ref_dt_count = 0
        # Set once the near-cap WARNING has fired, so it logs exactly once
        # per fetch rather than on every page past the threshold.
        near_cap_warned = False
        # Graceful stop flag for the `max_files` scope-limiter. Python lacks
        # labeled breaks, so we set this inside the asset loop and check it
        # after each page to unwind to the `return grib_files` path without
        # raising.
        max_files_reached = False
        # Early-exit for the edge case `max_files=0`: nothing to fetch, skip
        # the STAC walk entirely and emit the cap-reached log below.
        if self._max_files is not None and self._max_files <= 0:
            max_files_reached = True
        while url and not max_files_reached:
            page_count += 1
            if page_count > _MAX_PAGINATION_PAGES:
                raise AdapterError(
                    f"STAC pagination exceeded {_MAX_PAGINATION_PAGES} pages"
                )
            if not near_cap_warned and page_count >= _PAGINATION_WARNING_THRESHOLD:
                log.warning(
                    "nwp.pagination_near_cap",
                    page_count=page_count,
                    max_pagination_pages=_MAX_PAGINATION_PAGES,
                    cycle_time=str(cycle_time),
                )
                near_cap_warned = True
            try:
                resp = self._http_client.get(url)
                resp.raise_for_status()
            except httpx.TimeoutException as exc:
                raise AdapterError(f"STAC request timed out: {exc}") from exc
            except Exception as exc:
                raise AdapterError(f"STAC request failed: {exc}") from exc

            data = resp.json()
            for item in data.get("features", []):
                if max_files_reached:
                    break
                item_id = str(item.get("id", ""))
                # T2b (Plan 067): filter by forecast:reference_datetime property,
                # not ID prefix. MeteoSwiss STAC does not support CQL (Phase 1
                # T1.e confirmed: `filter=` is silently ignored on /items and
                # POST /search returns HTTP 400 "non-queriable parameter: filter"),
                # so the `?datetime=<cycle>/<cycle+120h>` range returns items
                # from every cycle whose forecast horizon overlaps that window.
                # Phase 1 H-C confirmed: 4 distinct ref_dts observed; only ~27.6%
                # belong to the target cycle. Drop the rest here — the server
                # won't do it for us. Property-based match also removes the
                # latent coupling to the undocumented item-ID convention
                # (Phase 1 T1.d).
                feature_ref_dt = item.get("properties", {}).get(
                    "forecast:reference_datetime"
                )
                if feature_ref_dt != target_ref_dt:
                    continue
                matched_ref_dt_count += 1
                if not any(f"-{t}-" in item_id for t in allow_tokens):
                    log.debug(
                        "nwp.variable_skipped",
                        item_id=item_id,
                        reason="not_in_allowlist",
                    )
                    continue
                for asset_key, asset in item.get("assets", {}).items():
                    if not _is_grib_asset(asset_key, asset):
                        continue
                    href = str(asset.get("href", ""))
                    parsed_href = urlparse(href)
                    asset_identity = (parsed_href.netloc, parsed_href.path)
                    if asset_identity in seen_asset_identities:
                        dropped_duplicate_labels.append(f"{item_id}/{asset_key}")
                        log.debug(
                            "nwp.duplicate_asset_dropped",
                            item_id=item_id,
                            asset_key=asset_key,
                        )
                        continue
                    seen_asset_identities.add(asset_identity)
                    asset_size = asset.get("size")
                    bytes_add = (
                        int(asset_size)
                        if isinstance(asset_size, int)
                        else _ASSET_SIZE_ESTIMATE_BYTES
                    )
                    if accumulated_bytes + bytes_add > self._max_download_bytes:
                        log.error(
                            "nwp.size_cap_exceeded",
                            accumulated_bytes=accumulated_bytes,
                            max_download_bytes=self._max_download_bytes,
                            item_id=item_id,
                        )
                        raise BudgetExceededError(
                            f"Download size cap exceeded: "
                            f"{accumulated_bytes + bytes_add} "
                            f"> {self._max_download_bytes}",
                            kind="byte",
                            observed=accumulated_bytes + bytes_add,
                            limit=self._max_download_bytes,
                        )
                    file_path = self._download_asset(href, asset_key, scratch_dir)
                    _verify_grib_magic(file_path)
                    grib_files.append(file_path)
                    accumulated_bytes += bytes_add
                    log.debug(
                        "nwp.file_downloaded",
                        href=href,
                        local_path=str(file_path),
                    )
                    if len(grib_files) > _MAX_FILE_COUNT:
                        raise BudgetExceededError(
                            f"GRIB file count exceeded: "
                            f"{len(grib_files)} > {_MAX_FILE_COUNT}",
                            kind="file_count",
                            observed=len(grib_files),
                            limit=_MAX_FILE_COUNT,
                        )
                    if (
                        self._max_files is not None
                        and len(grib_files) >= self._max_files
                    ):
                        # Scope-limiter cap reached. Stop gracefully — break
                        # out of the asset loop; the outer `while url` loop
                        # sees ``max_files_reached`` and unwinds to the
                        # `return grib_files` path without raising.
                        max_files_reached = True
                        break
                if max_files_reached:
                    break

            if max_files_reached:
                break
            url = ""
            for link in data.get("links", []):
                if link.get("rel") == "next":
                    url = str(link["href"])
                    if not url.startswith(self._stac_base_url + "/"):
                        raise AdapterError(
                            f"STAC pagination URL {url!r} does not match base URL"
                        )
                    break

        if max_files_reached:
            log.info(
                "nwp.fetch_cap_reached",
                files_fetched=len(grib_files),
                max_files_cap=self._max_files,
                cycle_time=str(cycle_time),
            )
        if dropped_duplicate_labels:
            log.warning(
                "nwp.duplicate_assets_dropped",
                dropped_count=len(dropped_duplicate_labels),
                dropped=dropped_duplicate_labels,
                cycle_time=str(cycle_time),
            )
        if not grib_files and not max_files_reached:
            raise AdapterError(
                f"No matching GRIB2 files for cycle_time={cycle_time.isoformat()} "
                f"(allowlist tokens: {allow_tokens})"
            )
        # Plan 140 T2 observability: log the actual page count + matched
        # target-cycle item count on every successful fetch, so the next
        # treadmill breach is visible as a trend in logs, not just a silent
        # outage once the cap is hit. This is a narrower, STAC-walk-scoped
        # event distinct from the canonical `nwp.fetch_completed` emitted by
        # the caller (fetch_forecasts) after parse/archive/extraction also
        # succeed — reusing that name here would let ops greps see a false
        # success signal if `_parse_grib_files` fails immediately after.
        walk_duration_ms = int((time.perf_counter() - walk_t0) * 1000)
        log.info(
            "nwp.stac_walk_completed",
            duration_ms=walk_duration_ms,
            page_count=page_count,
            matched_ref_dt_count=matched_ref_dt_count,
            files_fetched=len(grib_files),
            cycle_time=str(cycle_time),
        )
        return grib_files

    def _download_asset(self, href: str, asset_key: str, scratch_dir: Path) -> Path:
        if not href.startswith("https://"):
            raise AdapterError(f"Refusing non-HTTPS asset URL: {href!r}")
        parsed_href = urlparse(href)
        url_path = parsed_href.path
        file_name = url_path.rsplit("/", 1)[-1] or f"{asset_key}.grib2"
        file_name = Path(file_name).name
        # Plan 237 T1 part 2: make the destination collision-proof. Two
        # DIFFERENT assets can share one basename -- MeteoSwiss encodes
        # cycle/step/variable/variant in the name, but cross-item basename
        # uniqueness is never enforced. Insert a short digest of the
        # collision-safe identity (`netloc` + `path`, no signed query)
        # before the suffix, so two different assets never overwrite one
        # file on disk. Belt-and-braces behind part 1's exact-identity
        # dedup: a digest is collision-*resistant*, not injective. Keep the
        # existing filename tokens intact -- consumers assume flat files
        # whose names carry cycle/step/variable/variant.
        digest = hashlib.sha256(
            f"{parsed_href.netloc}{parsed_href.path}".encode()
        ).hexdigest()[:10]
        stem, sep, suffix = file_name.partition(".grib2")
        file_name = f"{stem}-{digest}{sep}{suffix}"
        dest = scratch_dir / file_name
        if not dest.resolve().is_relative_to(scratch_dir.resolve()):
            raise AdapterError(f"Path traversal in asset href: {href!r}")
        try:
            with self._http_client.stream("GET", href) as resp:
                resp.raise_for_status()
                with dest.open("wb") as f:
                    for chunk in resp.iter_bytes(chunk_size=8192):
                        f.write(chunk)
        except httpx.TimeoutException as exc:
            raise AdapterError(f"Download timed out for {href}: {exc}") from exc
        except Exception as exc:
            raise AdapterError(f"Download failed for {href}: {exc}") from exc
        return dest

    def _parse_grib_files(
        self,
        grib_files: list[Path],
        *,
        cycle_time: UtcDatetime | None = None,
        window_end: UtcDatetime | None = None,
    ) -> xr.Dataset:
        # MeteoSwiss ICON-CH2-EPS publishes one GRIB message per file (one
        # member × one step × one variable × one 2D grid). `xr.open_mfdataset`
        # with combine="nested"/concat_dim="valid_time" is not the right tool:
        # its compat/coords/data_vars kwarg semantics collide when scalar
        # coords (member, step, valid_time) vary per file. We open each file
        # individually, group matched datasets by member, concat each group
        # along valid_time (sorted), then concat members.
        datasets: list[xr.Dataset] = []
        # Parallel to PARAM_GROUPS: did this declared group yield a dataset?
        _group_parsed: list[bool] = [False] * len(self.PARAM_GROUPS)
        str_paths = [str(p) for p in grib_files]
        for _group_index, (_stac_token, short_name, type_of_level) in enumerate(
            self.PARAM_GROUPS
        ):
            per_file: list[xr.Dataset] = []
            for p in str_paths:
                try:
                    d = xr.open_dataset(
                        p,
                        engine="cfgrib",
                        # Plan 086: open lazily (dask-backed) so the per-message
                        # arrays are not materialized into RAM. Each ICON file
                        # is one GRIB message → dask chunks (1, 1, N); the
                        # downstream concat/merge/convert stay lazy, bounding the
                        # decompressed peak. The archive rechunks to match the
                        # on-disk encoding (see ZarrNwpGridStore.archive).
                        chunks={},
                        backend_kwargs={
                            "filter_by_keys": {
                                "shortName": short_name,
                                "typeOfLevel": type_of_level,
                            },
                            # Disable cfgrib .idx cache: the scratch path is a
                            # container-local /tmp and index files must not
                            # persist (read-only FS can fail the open).
                            "indexpath": "",
                        },
                    )
                except Exception:
                    # File doesn't contain this var/level — cfgrib raises.
                    continue
                # Filter may match metadata-only with empty data_vars — skip.
                if not d.data_vars:
                    d.close()
                    continue
                per_file.append(d)

            if not per_file:
                log.debug(
                    "nwp.param_parse_skipped",
                    short_name=short_name,
                    type_of_level=type_of_level,
                    error="no files matched filter",
                )
                continue

            try:
                combined = _combine_cfgrib_datasets(per_file)
            except Exception as exc:
                log.debug(
                    "nwp.param_parse_skipped",
                    short_name=short_name,
                    type_of_level=type_of_level,
                    error=str(exc),
                )
                for d in per_file:
                    d.close()
                continue

            datasets.append(combined)
            _group_parsed[_group_index] = True

        if not datasets:
            raise AdapterError("No parameter groups could be parsed from GRIB2 files")
        # Plan 237 (independent review): a WHOLLY absent parameter cannot be
        # detected from `merged.data_vars` -- it simply never appears, so the
        # NaN scan in `_assert_cycle_complete` would pass on a cycle that lost an
        # entire variable. Detect it HERE, where the loop still knows which
        # declared groups produced data. Keyed on the STAC token, not the cfgrib
        # data_var name: `PARAM_GROUPS` carries the GRIB shortName (`2t`) while
        # cfgrib exposes the variable as `t2m`, so a data_vars-name comparison
        # would false-positive on EVERY cycle.
        if len(datasets) != len(self.PARAM_GROUPS) and self._max_files is None:
            missing_groups = [
                token
                for (token, _short, _lvl), parsed in zip(
                    self.PARAM_GROUPS, _group_parsed, strict=False
                )
                if not parsed
            ]
            raise AdapterError(
                "NWP cycle incomplete: parameter group(s) wholly absent: "
                f"{missing_groups} (expected {len(self.PARAM_GROUPS)} groups, "
                f"parsed {len(datasets)})"
            )

        merged = xr.merge(datasets, compat="override")
        merged = convert_raw_dataset(merged)

        if "member" in merged.dims:
            n_members = merged.sizes["member"]
            if n_members < _MIN_ENSEMBLE_MEMBERS:
                raise AdapterError(
                    f"Only {n_members} ensemble members parsed, "
                    f"minimum {_MIN_ENSEMBLE_MEMBERS} required"
                )
            if n_members < 21:
                log.warning(
                    "nwp.missing_members",
                    found=n_members,
                    expected=21,
                )

        # Plan 237 T1 part 3: assert completeness so an incomplete cycle
        # fails with a named error instead of returning a NaN-filled
        # dataset that gets stored as real data. Skipped only when
        # `max_files` scopes the fetch to an asset-count cutoff with no
        # temporal boundary -- there is then no requested-step set to
        # intersect. Production never sets `max_files` (default None).
        if self._max_files is not None:
            log.info(
                "nwp.completeness_check_skipped",
                reason="max_files set: no temporal window to assert against",
                max_files=self._max_files,
            )
        elif cycle_time is not None and window_end is not None:
            _assert_cycle_complete(
                merged,
                _expected_valid_times(cycle_time, window_end),
                expected_members=range(_MIN_ENSEMBLE_MEMBERS + 1),
            )

        return merged
