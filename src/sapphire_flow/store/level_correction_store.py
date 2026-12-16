# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
# pyright: reportUnknownVariableType=false
from __future__ import annotations

import struct
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa

from sapphire_flow.db.metadata import level_corrections as t
from sapphire_flow.db.metadata import stations
from sapphire_flow.store._helpers import utc_from_row, utc_or_none
from sapphire_flow.types.ids import (
    LevelCorrectionId,
    RatingCurveId,
    StationId,
    TenantId,
)
from sapphire_flow.types.level_correction import (
    LevelCorrection,
    LevelCorrectionOverlapError,
)

if TYPE_CHECKING:
    from sapphire_flow.types.datetime import UtcDatetime

LOCK_NAMESPACE = 0x4C564343
"""First half of the two-integer advisory key ("LVCC"): distinct from the tenant
lock and the manual-stage lock. Migration 0104's operator trigger takes the same
key, so direct SQL and the store serialise per station."""

_SERIES = "automatic_water_level"
_TIMESTAMPTZ = sa.DateTime(timezone=True)


def _record(row: Any) -> LevelCorrection:
    return LevelCorrection(
        id=LevelCorrectionId(row.id),
        station_id=StationId(row.station_id),
        method=row.method,
        offset_m=row.offset_m,
        slope=row.slope,
        pivot_stage_m=row.pivot_stage_m,
        range_min_m=row.range_min_m,
        range_max_m=row.range_max_m,
        valid_from=utc_from_row(row.valid_from),
        valid_to=utc_or_none(row.valid_to),
        basis=row.basis,
        reason=row.reason,
        requested_by=row.requested_by,
        created_at=utc_from_row(row.created_at),
        surveyed_by=row.surveyed_by,
        survey_date=row.survey_date,
        stacks_on_proof_offset=row.stacks_on_proof_offset,
        confirmed_by=row.confirmed_by,
        confirmed_at=utc_or_none(row.confirmed_at),
        fit_start=utc_or_none(row.fit_start),
        fit_end=utc_or_none(row.fit_end),
        ended_by=row.ended_by,
        ended_at=utc_or_none(row.ended_at),
        end_reason=row.end_reason,
        offset_end_m=row.offset_end_m,
        rating_curve_id=(
            None if row.rating_curve_id is None else RatingCurveId(row.rating_curve_id)
        ),
    )


class PgLevelCorrectionStore:
    def __init__(self, conn: sa.Connection) -> None:
        self._conn = conn

    def lock_station(self, station_id: StationId) -> None:
        (key,) = struct.unpack(">i", station_id.bytes[:4])
        self._conn.execute(
            sa.select(sa.func.pg_advisory_xact_lock(LOCK_NAMESPACE, key))
        )

    def fetch_for_station(self, station_id: StationId) -> list[LevelCorrection]:
        rows = self._conn.execute(
            sa.select(t)
            .where(t.c.station_id == station_id)
            .order_by(t.c.valid_from, t.c.id)
        )
        return [_record(row) for row in rows]

    def fetch_open_for_tenant(self, tenant_id: TenantId) -> list[LevelCorrection]:
        rows = self._conn.execute(
            sa.select(t)
            .join(stations, stations.c.id == t.c.station_id)
            .where(stations.c.tenant_id == tenant_id, t.c.valid_to.is_(None))
            .order_by(t.c.station_id, t.c.valid_from, t.c.id)
        )
        return [_record(row) for row in rows]

    def fetch(self, record_id: LevelCorrectionId) -> LevelCorrection | None:
        row = self._conn.execute(sa.select(t).where(t.c.id == record_id)).first()
        return None if row is None else _record(row)

    def add(self, record: LevelCorrection) -> None:
        overlap = self._conn.execute(
            sa.select(t.c.id).where(
                t.c.station_id == record.station_id,
                t.c.series == _SERIES,
                sa.func.tstzrange(t.c.valid_from, t.c.valid_to, "[)").op("&&")(
                    sa.func.tstzrange(
                        sa.cast(record.valid_from, _TIMESTAMPTZ),
                        sa.cast(record.valid_to, _TIMESTAMPTZ),
                        "[)",
                    )
                ),
            )
        ).first()
        if overlap is not None:
            raise LevelCorrectionOverlapError(
                "the interval overlaps another level correction of the station"
            )
        values = {
            c.name: getattr(record, c.name)
            for c in t.columns
            if c.name != "series" and hasattr(record, c.name)
        }
        self._conn.execute(sa.insert(t).values(**values))

    def end(
        self,
        record_id: LevelCorrectionId,
        *,
        valid_to: UtcDatetime,
        ended_by: str,
        ended_at: UtcDatetime,
        end_reason: str,
    ) -> None:
        current = self.fetch(record_id)
        if current is None:
            raise ValueError("unknown level correction")
        if current.method == "linear_time":
            raise ValueError(
                "a time-linear correction has a fixed period and cannot be ended "
                "early; add a new correction instead"
            )
        if current.valid_to is not None:
            raise ValueError("the level correction is already ended or closed")
        if valid_to <= current.valid_from:
            raise ValueError("the end must be after the record's valid_from")
        result = self._conn.execute(
            sa.update(t)
            .where(t.c.id == record_id, t.c.valid_to.is_(None))
            .values(
                valid_to=valid_to,
                ended_by=ended_by,
                ended_at=ended_at,
                end_reason=end_reason,
            )
        )
        if result.rowcount != 1:
            raise ValueError("the level correction is already ended or closed")
