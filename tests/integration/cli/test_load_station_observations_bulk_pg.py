from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from sapphire_flow.types.enums import QcStatus
from tests.integration.cli.test_load_station_observations_pg import (
    TestWaterLevelWithDatum as _WaterLevelFixture,
)
from tests.integration.cli.test_load_station_observations_pg import _load, _stored

if TYPE_CHECKING:
    import pytest
    import sqlalchemy as sa


def _series(n: int, step: timedelta) -> str:
    start = datetime(2025, 1, 1, tzinfo=UTC)
    lines = [
        f"{(start + i * step).isoformat()},{2.0 + 0.001 * (i % 50):.3f}"
        for i in range(n)
    ]
    return "time,value\n" + "\n".join(lines) + "\n"


class TestBulkWaterLevelLoad:
    def test_one_call_over_thousands_of_rows_is_checked(
        self, db_connection: sa.Connection
    ) -> None:
        fixture = _WaterLevelFixture()
        station_id = fixture._make(db_connection)  # pyright: ignore[reportPrivateUsage]
        code = _load(
            db_connection,
            "water-level",
            _series(6000, timedelta(minutes=10)),
            fixture.CODE,
            fixture.NETWORK,
            ["--zone", "UTC"],
        )
        statuses = Counter(
            s for _, _, s in _stored(db_connection, station_id, "water_level")
        )
        assert (code, statuses) == (0, Counter({QcStatus.QC_PASSED: 6000}))

    def test_five_minute_file_is_refused_unless_unchecked_is_allowed(
        self, db_connection: sa.Connection, capsys: pytest.CaptureFixture[str]
    ) -> None:
        fixture = _WaterLevelFixture()
        station_id = fixture._make(db_connection)  # pyright: ignore[reportPrivateUsage]
        text = _series(300, timedelta(minutes=5))
        args = (fixture.CODE, fixture.NETWORK)

        refused = _load_or_rollback(db_connection, text, args, [])
        assert refused == 3
        assert "no_rule_declares_it" in capsys.readouterr().out

        assert _load_or_rollback(db_connection, text, args, ["--allow-unchecked"]) == 0
        statuses = Counter(
            s for _, _, s in _stored(db_connection, station_id, "water_level")
        )
        assert statuses == Counter({QcStatus.QC_UNCHECKED: 300})


def _load_or_rollback(
    conn: sa.Connection, text: str, args: tuple[str, str], extra: list[str]
) -> int:
    from sapphire_flow.cli.load_station_observations import LoadRolledBack

    try:
        return _load(
            conn, "water-level", text, args[0], args[1], ["--zone", "UTC", *extra]
        )
    except LoadRolledBack:
        return 3
