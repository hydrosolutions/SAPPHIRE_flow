# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false
# pyright: reportUnknownVariableType=false
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING

import sqlalchemy as sa

from sapphire_flow.db.metadata import (
    gauge_locations,
    gauge_zero_points,
    manual_stage_readings,
    observations,
)
from sapphire_flow.store._helpers import utc_from_row
from sapphire_flow.store.bafu_unit_read_filter import unit_read_predicate
from sapphire_flow.types.enums import ObservationSource, QcStatus
from sapphire_flow.types.gauge_link import GaugeLink, GaugeZeroPoint

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sapphire_flow.types.datetime import UtcDatetime
    from sapphire_flow.types.ids import StationId

MANUAL_LOOKBACK = timedelta(days=7)
PAIR_WINDOW = timedelta(minutes=60)
_ACCEPTED = (QcStatus.QC_PASSED, QcStatus.RAW, QcStatus.QC_UNCHECKED)


@dataclass(frozen=True, kw_only=True, slots=True)
class ManualCheckRow:
    link: GaugeLink
    manual_at: UtcDatetime
    manual_stage_m: float
    sensor_value_m: float | None
    pair_gap_minutes: float | None


class PgManualCheckStore:
    """Read only, reviewer-only: the latest manual reading per station that has a
    manual gauge row, paired with the nearest measured reading. One statement."""

    def __init__(self, conn: sa.Connection) -> None:
        self._conn = conn

    def fetch(
        self, station_ids: Sequence[StationId], as_of: UtcDatetime
    ) -> dict[StationId, ManualCheckRow]:
        loc = gauge_locations
        zp_m = gauge_zero_points.alias("zp_m")
        zp_a = gauge_zero_points.alias("zp_a")
        m = manual_stage_readings
        o = observations
        latest = (
            sa.select(m.c.timestamp, m.c.stage_m)
            .where(
                m.c.station_id == loc.c.station_id,
                m.c.superseded_at.is_(None),
                m.c.timestamp >= as_of - MANUAL_LOOKBACK,
                m.c.timestamp <= as_of,
            )
            .order_by(m.c.timestamp.desc())
            .limit(1)
            .lateral("latest")
        )
        gap = sa.func.abs(sa.extract("epoch", o.c.timestamp - latest.c.timestamp))
        sensor = (
            sa.select(o.c.value, gap.label("gap_s"))
            .where(
                o.c.station_id == loc.c.station_id,
                o.c.parameter == "water_level",
                o.c.source == ObservationSource.MEASURED.value,
                o.c.timestamp >= latest.c.timestamp - PAIR_WINDOW,
                o.c.timestamp <= latest.c.timestamp + PAIR_WINDOW,
                o.c.value.is_not(None),
                o.c.qc_status.in_([s.value for s in _ACCEPTED]),
                unit_read_predicate(o),
            )
            .order_by(gap)
            .limit(1)
            .lateral("sensor")
        )
        rows = self._conn.execute(
            sa.select(
                loc.c.id,
                loc.c.station_id,
                zp_m.c.zero_point_masl.label("m_zero"),
                zp_m.c.datum_status.label("m_status"),
                zp_a.c.zero_point_masl.label("a_zero"),
                zp_a.c.datum_status.label("a_status"),
                zp_a.c.feed_offset_m.label("a_offset"),
                latest.c.timestamp.label("manual_at"),
                latest.c.stage_m,
                sensor.c.value.label("sensor_value"),
                sensor.c.gap_s,
            )
            .select_from(loc)
            .join(
                zp_m,
                sa.and_(zp_m.c.location_id == loc.c.id, zp_m.c.gauge_kind == "manual"),
            )
            .outerjoin(
                zp_a,
                sa.and_(
                    zp_a.c.location_id == loc.c.id, zp_a.c.gauge_kind == "automatic"
                ),
            )
            .join(latest, sa.true())
            .outerjoin(sensor, sa.true())
            .where(loc.c.station_id.in_(list(station_ids)))
        ).all()
        return {row.station_id: _row(row) for row in rows}


def _row(row: sa.Row[tuple[object, ...]]) -> ManualCheckRow:
    automatic = (
        None
        if row.a_status is None
        else GaugeZeroPoint(
            gauge_kind="automatic",
            zero_point_masl=row.a_zero,
            datum_status=row.a_status,
            feed_offset_m=row.a_offset,
        )
    )
    link = GaugeLink(
        location_id=row.id,
        automatic=automatic,
        manual=GaugeZeroPoint(
            gauge_kind="manual",
            zero_point_masl=row.m_zero,
            datum_status=row.m_status,
            feed_offset_m=None,
        ),
    )
    sensor = None if row.sensor_value is None else float(row.sensor_value)
    return ManualCheckRow(
        link=link,
        manual_at=utc_from_row(row.manual_at),
        manual_stage_m=float(row.stage_m),
        sensor_value_m=sensor if sensor is not None and math.isfinite(sensor) else None,
        pair_gap_minutes=None if row.gap_s is None else float(row.gap_s) / 60,
    )
