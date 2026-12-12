from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

import polars as pl
import structlog

from sapphire_flow.types.dataset_provenance import (
    DatasetProvenance,
    ValueSource,
    classify_value_source,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from datetime import datetime, timedelta

    from sapphire_flow.protocols.stores import ModelArtifactStore
    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.ids import ArtifactId, RatingCurveId, StationId
    from sapphire_flow.types.model import GroupTrainingData, StationTrainingData
    from sapphire_flow.types.observation import Observation
    from sapphire_flow.types.rating_curve import RatingCurve

log = structlog.get_logger()

SIDECAR_SCHEMA_VERSION = 2
PROVENANCE_COLUMNS = (
    "timestamp",
    "value_source",
    "delivery_id",
    "sources",
    "rating_curve_id",
    "rating_curve_version",
    "correction_version",
)


class CurveByIdReader(Protocol):
    def fetch_curve_by_id(
        self,
        station_id: StationId,
        curve_id: RatingCurveId,
        *,
        include_dated: bool = False,
    ) -> RatingCurve | None: ...


def _join(values: Sequence[str | None]) -> str | None:
    distinct = sorted({v for v in values if v is not None})
    return ",".join(distinct) if distinct else None


def _join_numeric(values: set[int | None]) -> str | None:
    return ",".join(str(v) for v in sorted(v for v in values if v is not None)) or None


def observation_provenance(
    obs: Observation, curve_versions: Mapping[RatingCurveId, int]
) -> DatasetProvenance:
    curve_id = obs.rating_curve_id
    return DatasetProvenance(
        value_source=classify_value_source(obs.source, obs.delivery_id),
        delivery_id=obs.delivery_id,
        rating_curve_id=curve_id,
        rating_curve_version=curve_versions.get(curve_id) if curve_id else None,
    )


def build_target_provenance(
    *,
    station_id: StationId,
    observations: Sequence[Observation],
    target_timestamps: Sequence[datetime],
    bucket_of: Callable[[UtcDatetime], UtcDatetime],
    rating_curve_store: CurveByIdReader | None,
) -> pl.DataFrame:
    """One row per ``target_timestamps`` entry, built from the same observations.

    ``bucket_of`` maps an observation time to its resampled step (the identity
    when the target frame was not re-bucketed).
    """
    curve_ids = {o.rating_curve_id for o in observations if o.rating_curve_id}
    curve_versions: dict[RatingCurveId, int] = {}
    if rating_curve_store is not None:
        for curve_id in curve_ids:
            curve = rating_curve_store.fetch_curve_by_id(
                station_id, curve_id, include_dated=True
            )
            if curve is None:
                log.warning(
                    "dataset_provenance.rating_curve_missing",
                    station_id=str(station_id),
                    rating_curve_id=str(curve_id),
                )
            else:
                curve_versions[curve_id] = curve.version

    known = set(target_timestamps)
    by_step: dict[datetime, list[DatasetProvenance]] = {}
    for obs in observations:
        step = obs.timestamp if obs.timestamp in known else bucket_of(obs.timestamp)
        by_step.setdefault(step, []).append(observation_provenance(obs, curve_versions))

    rows: list[dict[str, object]] = []
    for ts in target_timestamps:
        group = by_step.get(ts, [])
        sources = sorted({p.value_source for p in group})
        value_source: ValueSource | None = (
            None if not sources else (sources[0] if len(sources) == 1 else "mixed")  # type: ignore[assignment]
        )
        versions = {p.rating_curve_version for p in group} - {None}
        rows.append(
            {
                "timestamp": ts,
                "value_source": value_source,
                "delivery_id": _join([p.delivery_id for p in group]),
                "sources": ",".join(sources) if sources else None,
                "rating_curve_id": _join(
                    [
                        str(p.rating_curve_id) if p.rating_curve_id else None
                        for p in group
                    ]
                ),
                "rating_curve_version": _join_numeric(versions),
                "correction_version": None,
            }
        )
    schema: dict[str, pl.DataType | type[pl.DataType]] = {
        c: pl.Utf8 for c in PROVENANCE_COLUMNS
    }
    schema["timestamp"] = pl.Datetime("us", "UTC")
    return pl.DataFrame(rows, schema=schema)


_RUN_KEYS = (
    "value_source",
    "sources",
    "delivery_id",
    "rating_curve_id",
    "rating_curve_version",
    "correction_version",
)


def provenance_periods(frame: pl.DataFrame, step: timedelta) -> pl.DataFrame:
    """Run-length encode: consecutive steps with identical fields become one period.

    ``end`` is the inclusive last step. A gap (next stamp not exactly one ``step``
    after the previous) or any field change starts a new period.
    """
    if frame.is_empty():
        return (
            frame.select("timestamp", *_RUN_KEYS)
            .rename({"timestamp": "start"})
            .with_columns(end=pl.col("start"))
        )
    frame = frame.sort("timestamp")
    changed = pl.any_horizontal(
        pl.col(k).ne_missing(pl.col(k).shift(1)) for k in _RUN_KEYS
    ) | (pl.col("timestamp") - pl.col("timestamp").shift(1)).ne_missing(step)
    return (
        frame.with_columns(_run=changed.cum_sum())
        .group_by("_run", maintain_order=True)
        .agg(
            [
                pl.col("timestamp").min().alias("start"),
                pl.col("timestamp").max().alias("end"),
                *[pl.col(k).first() for k in _RUN_KEYS],
            ]
        )
        .select("start", "end", *_RUN_KEYS)
    )


def expand_periods(periods: pl.DataFrame, step: timedelta) -> pl.DataFrame:
    """Inverse of :func:`provenance_periods` (used by readers and tests)."""
    parts = [
        pl.DataFrame(
            {"timestamp": pl.datetime_range(r["start"], r["end"], step, eager=True)}
        ).with_columns(*[pl.lit(r[k], dtype=pl.Utf8).alias(k) for k in _RUN_KEYS])
        for r in periods.iter_rows(named=True)
    ]
    return pl.concat(parts).select(*PROVENANCE_COLUMNS) if parts else periods.clear()


def _periods_json(periods: pl.DataFrame) -> list[dict[str, object]]:
    return [
        {k: (v.isoformat() if k in ("start", "end") else v) for k, v in row.items()}
        for row in periods.iter_rows(named=True)
    ]


def sidecar_payload(
    provenance: Mapping[StationId, pl.DataFrame],
    delivered_data_provider: str | None,
    step: timedelta,
) -> dict[str, object]:
    stations: dict[str, object] = {}
    for sid, frame in sorted(provenance.items(), key=lambda kv: str(kv[0])):
        periods = _periods_json(provenance_periods(frame, step))
        canonical = json.dumps(periods, sort_keys=True, separators=(",", ":"))
        counts = frame.group_by("value_source").len().sort("value_source")
        stations[str(sid)] = {
            "sha256": hashlib.sha256(canonical.encode()).hexdigest(),
            "counts": dict(zip(counts["value_source"], counts["len"], strict=True)),
            "periods": periods,
        }
    return {
        "schema_version": SIDECAR_SCHEMA_VERSION,
        "delivered_data_provider": delivered_data_provider,
        "step_seconds": int(step.total_seconds()),
        "stations": stations,
    }


def sidecar_path(artifact_path: str | Path) -> Path:
    return Path(artifact_path).with_suffix(".provenance.json")


def provenance_of(
    data: StationTrainingData | GroupTrainingData, station_id: StationId | None
) -> dict[StationId, pl.DataFrame]:
    frames = data.target_provenance
    if frames is None:
        return {}
    if isinstance(frames, pl.DataFrame):
        return {station_id: frames} if station_id is not None else {}
    return dict(frames)


def write_training_sidecar(
    artifact_store: ModelArtifactStore,
    artifact_id: ArtifactId,
    data: StationTrainingData | GroupTrainingData | None,
    station_id: StationId | None,
    delivered_data_provider: str | None,
) -> Path | None:
    """Best-effort and loud: a failed write never fails training."""
    try:
        if data is None:
            return None
        frames = provenance_of(data, station_id)
        if not frames:
            return None
        record = artifact_store.fetch_artifact_record(artifact_id)
        if record is None:
            return None
        path = sidecar_path(record.artifact_path)
        payload = sidecar_payload(frames, delivered_data_provider, data.time_step)
        path.write_text(json.dumps(payload, sort_keys=True))
    except Exception as exc:  # noqa: BLE001 — sidecar must never fail training
        log.error(
            "dataset_provenance.sidecar_failed",
            artifact_id=str(artifact_id),
            error=str(exc),
        )
        return None
    return path
