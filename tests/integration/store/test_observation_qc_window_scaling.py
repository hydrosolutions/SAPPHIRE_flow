from __future__ import annotations

import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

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
    def test_segments_match_the_0078_definition_around_holds_and_siblings(
        self, db_connection: sa.Connection, station: tuple[StationId, TenantId]
    ) -> None:
        for hours in range(1, 12):
            for source in (
                ("measured", "manual_import") if hours in (2, 6) else ("measured",)
            ):
                db_connection.execute(
                    sa.insert(observations).values(
                        id=uuid4(),
                        station_id=station[0],
                        timestamp=NOW + timedelta(hours=hours),
                        parameter="discharge",
                        source=source,
                        value=1.0,
                        qc_status="raw",
                    )
                )
        hold(
            db_connection,
            station,
            start=NOW + timedelta(hours=3),
            end=NOW + timedelta(hours=5),
        )
        hold(
            db_connection,
            station,
            start=NOW + timedelta(hours=7, minutes=30),
            end=NOW + timedelta(hours=8, minutes=30),
        )
        _install_0078_definition(db_connection)
        params = {
            "s": station[0],
            "a": NOW - timedelta(days=1),
            "b": NOW + timedelta(days=1),
        }

        new = _rows(db_connection, "observation_qc_window", params)
        old = _rows(db_connection, "observation_qc_window_0078", params)

        assert len(new) > 8
        assert len({row[3] for row in new}) > 2
        assert new == old


class TestQcWindowScaling:
    def test_twenty_thousand_fresh_rows_are_read_in_seconds(
        self, db_connection: sa.Connection, station: tuple[StationId, TenantId]
    ) -> None:
        # Rows far beyond anything the planner has statistics for: the segment
        # join used to be planned as a nested loop (quadratic, ~30 s here).
        start = datetime(2035, 1, 1, tzinfo=UTC)
        db_connection.execute(
            sa.text(
                "INSERT INTO observations(id, station_id, timestamp, parameter, "
                "value, source, qc_status, created_at) "
                "SELECT gen_random_uuid(), :s, CAST(:t AS timestamptz) + "
                "(i * 600) * interval '1 second', 'discharge', 1.0, 'measured', "
                "'raw', now() FROM generate_series(0, 19999) i"
            ),
            {"s": station[0], "t": start},
        )
        started = time.monotonic()
        count = db_connection.execute(
            sa.text(f"SELECT count(*) FROM public.observation_qc_window{_CALL}"),
            {"s": station[0], "a": start, "b": start + timedelta(days=365)},
        ).scalar_one()
        assert count == 20_000
        assert time.monotonic() - started < 10
