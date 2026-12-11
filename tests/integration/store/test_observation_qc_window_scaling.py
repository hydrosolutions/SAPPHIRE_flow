from __future__ import annotations

import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
import sqlalchemy as sa

from sapphire_flow.db.metadata import observations
from tests.integration.store.test_bafu_unit_read_filter import NOW, hold
from tests.integration.store.test_bafu_unit_read_filter import station as station

if TYPE_CHECKING:
    from sapphire_flow.types.ids import StationId, TenantId

_OLD = (
    Path(__file__).parents[3] / "alembic" / "versions" / "0078_observation_qc_window.py"
)
_CALL = "(:s, 'discharge', :a, :b, NULL)"


def _install_0078_definition(conn: sa.Connection) -> None:
    match = re.search(
        r"(CREATE FUNCTION public\.observation_qc_window\(.*?\$\$);",
        _OLD.read_text(),
        re.DOTALL,
    )
    assert match is not None
    conn.exec_driver_sql(
        match.group(1).replace("observation_qc_window", "observation_qc_window_0078")
    )


def _rows(
    conn: sa.Connection, name: str, params: dict[str, object]
) -> list[tuple[object, ...]]:
    result = conn.execute(
        sa.text(f"SELECT * FROM public.{name}{_CALL} ORDER BY observation_id"), params
    )
    return [tuple(r) for r in result]


class TestQcWindowSegments:
    def _insert(
        self, conn: sa.Connection, station_id: object, when: datetime, source: str
    ) -> None:
        conn.execute(
            sa.insert(observations).values(
                id=uuid4(),
                station_id=station_id,
                timestamp=when,
                parameter="discharge",
                source=source,
                value=1.0,
                qc_status="raw",
            )
        )

    def test_segments_match_the_0078_definition_around_holds_and_siblings(
        self, db_connection: sa.Connection, station: tuple[StationId, TenantId]
    ) -> None:
        at = lambda h, m=0: NOW + timedelta(hours=h, minutes=m)  # noqa: E731
        for hours in range(1, 12):
            self._insert(db_connection, station[0], at(hours), "measured")
        # Same-instant manual siblings: before the hold, at its opener (hour 3,
        # held measured beside an eligible manual reading), at its release
        # (hour 5), and beside a held measured reading at the synthetic 7:30
        # boundary. Hours 9:15 and 10:15 below are boundary instants without
        # any cohort row.
        for when in (at(2), at(3), at(5), at(7, 30), at(8)):
            self._insert(db_connection, station[0], when, "manual_import")
        self._insert(db_connection, station[0], at(7, 30), "measured")
        hold(db_connection, station, start=at(3), end=at(5))
        hold(db_connection, station, start=at(7, 30), end=at(8, 30))
        hold(db_connection, station, start=at(9, 15), end=at(10, 15))
        _install_0078_definition(db_connection)
        params = {"s": station[0], "a": at(-24), "b": at(48)}

        new = _rows(db_connection, "observation_qc_window", params)
        old = _rows(db_connection, "observation_qc_window_0078", params)
        by_instant = {
            row[0]: row[1]
            for row in db_connection.execute(
                sa.text(
                    "SELECT w.observation_id, o.timestamp "
                    "FROM public.observation_qc_window"
                    "(:s, 'discharge', :a, :b, NULL) w "
                    "JOIN observations o ON o.id = w.observation_id"
                ),
                params,
            )
        }
        segments: dict[datetime, set[object]] = {}
        for row in new:
            segments.setdefault(by_instant[row[0]], set()).add(row[3])

        assert new == old
        assert all(len(found) == 1 for found in segments.values())
        for opener in (at(3), at(5), at(7, 30)):
            before = max(t for t in segments if t < opener)
            (earlier,) = segments[before]
            (here,) = segments[opener]
            assert here > earlier  # type: ignore[operator]
        assert len({seg for found in segments.values() for seg in found}) > 4


def _read_seconds(
    conn: sa.Connection, station_id: object, rows: int, year: int
) -> float:
    start = datetime(year, 1, 1, tzinfo=UTC)
    conn.execute(
        sa.text(
            "INSERT INTO observations(id, station_id, timestamp, parameter, "
            "value, source, qc_status, created_at) "
            "SELECT gen_random_uuid(), :s, CAST(:t AS timestamptz) + "
            "(i * 600) * interval '1 second', 'discharge', 1.0, 'measured', "
            "'raw', now() FROM generate_series(0, :n) i"
        ),
        {"s": station_id, "t": start, "n": rows - 1},
    )
    started = time.monotonic()
    count = conn.execute(
        sa.text(f"SELECT count(*) FROM public.observation_qc_window{_CALL}"),
        {"s": station_id, "a": start, "b": start + timedelta(days=365)},
    ).scalar_one()
    assert count == rows
    return time.monotonic() - started


@pytest.mark.timing
class TestQcWindowScaling:
    def test_read_time_grows_linearly_with_fresh_rows(
        self, db_connection: sa.Connection, station: tuple[StationId, TenantId]
    ) -> None:
        # Rows far beyond anything the planner has statistics for: the segment
        # join used to be planned as a nested loop. Quadratic growth means a
        # 4x larger window costs ~16x; linear costs ~4x. The ratio is machine
        # independent, so a slow runner does not flip it.
        small = _read_seconds(db_connection, station[0], 5_000, 2035)
        large = _read_seconds(db_connection, station[0], 20_000, 2040)
        ratio = large / max(small, 0.05)
        assert ratio < 9, (
            f"ratio={ratio:.1f} limit=9 small={small:.2f}s large={large:.2f}s"
        )
