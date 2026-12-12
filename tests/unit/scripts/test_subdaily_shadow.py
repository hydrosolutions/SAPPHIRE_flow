"""Plan 805 Track B1: the shadow runner scripts, tested without DB or model."""

from __future__ import annotations

import sys
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import polars as pl
import pytest
import sqlalchemy as sa

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
sys.path.insert(0, str(_SCRIPTS))
import m3_core as core  # noqa: E402
import subdaily_shadow_core as sc  # noqa: E402
import subdaily_shadow_run as sr  # noqa: E402

H = timedelta(hours=1)
ISSUE = datetime(2026, 11, 13, 12, tzinfo=UTC)
DAY0 = ISSUE.replace(hour=0)


def hours(start: datetime, end: datetime) -> list[datetime]:
    """End stamps in (start, end]."""
    n = int((end - start) / H)
    return [start + H * k for k in range(1, n + 1)]


def hourly_q(
    end: datetime = ISSUE, days: int = 215, value: float = 10.0
) -> pl.DataFrame:
    stamps = hours(end - timedelta(days=days), end)
    return pl.DataFrame(
        {"station_code": "2009", "valid_time_utc": stamps, "truth": value},
        schema={
            "station_code": pl.String,
            "valid_time_utc": core.TS,
            "truth": pl.Float64,
        },
    )


def control_past(issue: datetime = ISSUE) -> pl.DataFrame:
    cycles = [issue - timedelta(hours=6 * k) for k in range(0, 40)]
    rows = [(c, c + H * lead, 1.0, 5.0) for c in cycles for lead in range(0, 13)]
    return pl.DataFrame(
        rows,
        schema={
            "cycle_time": core.TS,
            "valid_time": core.TS,
            "precip": pl.Float64,
            "t2m": pl.Float64,
        },
        orient="row",
    )


def future(issue: datetime = ISSUE, members: int = 21) -> pl.DataFrame:
    rows = [
        (issue, m, issue + H * lead, 0.5, 4.0)
        for m in range(members)
        for lead in range(0, 97)
    ]
    return pl.DataFrame(
        rows,
        schema={
            "cycle_time": core.TS,
            "member_id": pl.Int64,
            "valid_time": core.TS,
            "precip": pl.Float64,
            "t2m": pl.Float64,
        },
        orient="row",
    )


def reanalysis(newest: datetime = DAY0 - timedelta(days=1)) -> pl.DataFrame:
    days = [newest - timedelta(days=k) for k in range(215)]
    return pl.DataFrame(
        {"day": days, "precip": 2.0, "t2m": 3.0},
        schema={"day": core.TS, "precip": pl.Float64, "t2m": pl.Float64},
    )


def raw(**over: Any) -> sc.RawGaugeData:
    base = {
        "hourly_q": hourly_q(),
        "control_past": control_past(),
        "future": future(),
        "reanalysis": reanalysis(),
    }
    return sc.RawGaugeData(**{**base, **over})


def drop_hours(frame: pl.DataFrame, start: datetime, n: int) -> pl.DataFrame:
    gone = [start + H * k for k in range(n)]
    return frame.filter(~pl.col("valid_time_utc").is_in(gone))


class TestIssueTime:
    def test_latest_nominal_cycle_floors_to_six_hours(self) -> None:
        now = datetime(2026, 12, 12, 17, 59, tzinfo=UTC)
        assert sc.latest_nominal_cycle(now) == datetime(2026, 12, 12, 12, tzinfo=UTC)

    def test_non_nominal_issue_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="nominal"):
            sc.parse_issue("2026-12-12T13:00Z")

    def test_missed_is_measured_from_the_nominal_time(self) -> None:
        assert not sc.is_missed(ISSUE, ISSUE + timedelta(hours=12))
        assert sc.is_missed(ISSUE, ISSUE + timedelta(hours=12, minutes=1))

    def test_the_missed_threshold_is_configurable(self) -> None:
        late = ISSUE + timedelta(hours=7)
        assert sc.is_missed(ISSUE, late, timedelta(hours=6))
        assert not sc.is_missed(ISSUE, late)

    def test_scheduled_run_takes_the_newest_cycle_at_least_seven_hours_old(
        self,
    ) -> None:
        got = sc.latest_due_issue(ISSUE + timedelta(hours=6, minutes=59))
        assert got == ISSUE - timedelta(hours=6)
        assert sc.latest_due_issue(ISSUE + timedelta(hours=7)) == ISSUE


class TestHappyPath:
    def test_inputs_have_every_required_step(self) -> None:
        got = sc.assemble_gauge("2009", raw(), ISSUE)
        assert isinstance(got, sc.GaugeInputs)
        assert got.past3h.height == core.PAST_STEPS
        assert got.past_daily.height == core.PAST_DAYS
        assert got.future3h["member_id"].n_unique() == 21
        assert got.future3h.height == 21 * core.FUTURE_STEPS
        assert got.future_daily.height == 21 * core.FUTURE_DAYS
        assert got.icon_filled_days == 0


class TestDischarge:
    def test_missing_day_in_the_210_is_a_past_discharge_failure(self) -> None:
        gone = DAY0 - timedelta(days=100)
        q = drop_hours(hourly_q(), gone + H, 24)  # all 24 hours of that CET day
        got = sc.assemble_gauge("2009", raw(hourly_q=q), ISSUE)
        assert isinstance(got, sc.GaugeFailure)
        assert got.reason is sc.Reason.PAST_DISCHARGE

    def test_day_with_23_of_24_hours_is_accepted(self) -> None:
        day = DAY0 - timedelta(days=100)
        q = drop_hours(hourly_q(), day, 1)
        assert isinstance(
            sc.assemble_gauge("2009", raw(hourly_q=q), ISSUE), sc.GaugeInputs
        )

    def test_day_with_22_of_24_hours_fails(self) -> None:
        day = DAY0 - timedelta(days=100)
        q = drop_hours(hourly_q(), day, 2)
        got = sc.assemble_gauge("2009", raw(hourly_q=q), ISSUE)
        assert isinstance(got, sc.GaugeFailure)
        assert got.reason is sc.Reason.PAST_DISCHARGE

    def test_incomplete_last_three_hour_bin_fails(self) -> None:
        # newest readings lag: the hour ending at the issue is not there yet
        q = hourly_q(end=ISSUE - H)
        got = sc.assemble_gauge("2009", raw(hourly_q=q), ISSUE)
        assert isinstance(got, sc.GaugeFailure)
        assert got.reason is sc.Reason.PAST_DISCHARGE

    def test_one_missing_hour_in_the_56_bins_fails(self) -> None:
        q = drop_hours(hourly_q(), ISSUE - timedelta(days=3), 1)
        got = sc.assemble_gauge("2009", raw(hourly_q=q), ISSUE)
        assert isinstance(got, sc.GaugeFailure)
        assert got.reason is sc.Reason.PAST_DISCHARGE


class TestDischargeSeam:
    def _write_file(self, root: Path, starts: list[datetime], value: float) -> None:
        path = root / "q_hourly" / "2009" / "2026.parquet"
        path.parent.mkdir(parents=True)
        pl.DataFrame(
            {
                "raw_timestamp_utc": [s.strftime("%Y-%m-%dT%H:%M:%SZ") for s in starts],
                "value_m3s": value,
            }
        ).write_parquet(path)

    def _readings(
        self, first_end: datetime, n_hours: int, value: float
    ) -> pl.DataFrame:
        stamps = [
            first_end - H + timedelta(minutes=10 * k) for k in range(1, 6 * n_hours + 1)
        ]
        return pl.DataFrame(
            {"station_code": "2009", "timestamp": stamps, "value": value},
            schema={
                "station_code": pl.String,
                "timestamp": core.TS,
                "value": pl.Float64,
            },
        )

    def test_802_start_stamps_become_end_stamps(self, tmp_path: Path) -> None:
        start = datetime(2026, 11, 1, 0, tzinfo=UTC)
        self._write_file(tmp_path, [start], 7.0)
        got = sc.load_plan802_hourly(tmp_path, "2009", [2026])
        assert got["valid_time_utc"].to_list() == [start + H]

    def test_missing_files_give_no_rows_not_an_error(self, tmp_path: Path) -> None:
        assert sc.load_plan802_hourly(tmp_path, "2009", [2026]).is_empty()

    def test_readings_continue_after_the_802_end(self, tmp_path: Path) -> None:
        starts = [datetime(2026, 11, 1, tzinfo=UTC) + H * k for k in range(24 * 5)]
        self._write_file(tmp_path, starts, 7.0)  # last end stamp: 11-06 00:00
        p802 = sc.load_plan802_hourly(tmp_path, "2009", [2026])
        end802 = p802["valid_time_utc"].max()
        hourly = sc.hourly_from_readings(self._readings(end802 + H, 48, 9.0))
        merged = sc.merge_hourly(p802, hourly, ISSUE)
        assert merged["valid_time_utc"].n_unique() == merged.height
        assert merged.filter(pl.col("valid_time_utc") == end802)["truth"][0] == 7.0
        assert merged.filter(pl.col("valid_time_utc") == end802 + H)["truth"][0] == 9.0
        steps = merged["valid_time_utc"].diff().drop_nulls().unique().to_list()
        assert steps == [H]

    def test_802_wins_in_the_overlap(self, tmp_path: Path) -> None:
        starts = [datetime(2026, 11, 1, tzinfo=UTC) + H * k for k in range(48)]
        self._write_file(tmp_path, starts, 7.0)
        p802 = sc.load_plan802_hourly(tmp_path, "2009", [2026])
        overlap = sc.hourly_from_readings(
            self._readings(datetime(2026, 11, 1, 1, tzinfo=UTC), 48, 99.0)
        )
        merged = sc.merge_hourly(p802, overlap, ISSUE)
        assert merged["truth"].unique().to_list() == [7.0]

    def test_hour_needs_five_of_six_readings(self) -> None:
        full = self._readings(datetime(2026, 11, 1, 1, tzinfo=UTC), 1, 4.0)
        assert sc.hourly_from_readings(full.head(5)).height == 1
        assert sc.hourly_from_readings(full.head(4)).is_empty()

    def test_precedence_is_802_then_live_file_then_readings(self) -> None:
        def layer(hour_list: list[int], value: float) -> pl.DataFrame:
            stamps = [datetime(2026, 11, 1, h, tzinfo=UTC) for h in hour_list]
            return pl.DataFrame(
                {"station_code": "2009", "valid_time_utc": stamps, "truth": value},
                schema=sc.empty_hourly().schema,
            )

        merged = sc.merge_layers(
            [layer([1, 2], 1.0), layer([2, 3, 4], 2.0), layer([4, 5, 7], 3.0)], ISSUE
        )
        assert dict(
            zip(merged["valid_time_utc"].dt.hour(), merged["truth"], strict=True)
        ) == {
            1: 1.0,
            2: 1.0,
            3: 2.0,
            4: 2.0,
            5: 3.0,
            7: 3.0,
        }  # hour 6 stays absent: nothing is filled

    def test_live_file_continues_after_the_802_end_and_before_readings(
        self, tmp_path: Path
    ) -> None:
        for name, starts, value in (
            ("802", [datetime(2026, 10, 31, 22, tzinfo=UTC)], 7.0),
            (
                "live",
                [
                    datetime(2026, 10, 31, 23, tzinfo=UTC),
                    datetime(2026, 11, 1, 0, tzinfo=UTC),
                ],
                8.0,
            ),
        ):
            path = tmp_path / name / "q_hourly" / "2009"
            path.mkdir(parents=True)
            pl.DataFrame(
                {
                    "raw_timestamp_utc": [
                        x.strftime("%Y-%m-%dT%H:%M:%SZ") for x in starts
                    ],
                    "value_m3s": value,
                }
            ).write_parquet(path / f"{starts[0].year}.parquet")
        p802 = sc.load_plan802_hourly(tmp_path / "802", "2009", [2026])
        live = sc.load_plan802_hourly(tmp_path / "live", "2009", [2026])
        merged = sc.merge_layers([p802, live, sc.empty_hourly()], ISSUE)
        assert merged["truth"].to_list() == [7.0, 8.0, 8.0]
        assert merged["valid_time_utc"].diff().drop_nulls().unique().to_list() == [H]

    def test_readings_after_the_issue_are_cut(self) -> None:
        late = self._readings(ISSUE + H, 3, 50.0)
        merged = sc.merge_hourly(
            sc.empty_hourly(), sc.hourly_from_readings(late), ISSUE
        )
        assert merged.is_empty()


class TestIconFilledDays:
    def _with_newest_missing(self, n: int) -> sc.RawGaugeData:
        newest = DAY0 - timedelta(days=1 + n)
        return raw(reanalysis=reanalysis(newest))

    @pytest.mark.parametrize("n", [1, 2, 3])
    def test_trailing_days_come_from_icon_and_are_flagged(self, n: int) -> None:
        got = sc.assemble_gauge("2009", self._with_newest_missing(n), ISSUE)
        assert isinstance(got, sc.GaugeInputs)
        assert got.icon_filled_days == n
        newest = got.past_daily.sort("day").tail(n)
        assert newest["precip"].to_list() == [24.0] * n  # 24 h x 1 mm
        assert newest["t2m"].to_list() == [5.0] * n

    def test_more_than_three_days_is_a_past_weather_failure(self) -> None:
        got = sc.assemble_gauge("2009", self._with_newest_missing(4), ISSUE)
        assert isinstance(got, sc.GaugeFailure)
        assert got.reason is sc.Reason.PAST_WEATHER

    def test_a_gap_before_the_newest_days_is_not_filled(self) -> None:
        r = reanalysis()
        r = r.filter(pl.col("day") != DAY0 - timedelta(days=50))
        got = sc.assemble_gauge("2009", raw(reanalysis=r), ISSUE)
        assert isinstance(got, sc.GaugeFailure)
        assert got.reason is sc.Reason.PAST_WEATHER

    def test_icon_without_a_complete_day_fails(self) -> None:
        cp = control_past().filter(
            pl.col("valid_time") != DAY0 - timedelta(days=1) + 5 * H
        )
        got = sc.assemble_gauge(
            "2009",
            raw(reanalysis=reanalysis(DAY0 - timedelta(days=2)), control_past=cp),
            ISSUE,
        )
        assert isinstance(got, sc.GaugeFailure)
        assert got.reason is sc.Reason.PAST_WEATHER


class TestFutureWeather:
    def test_missing_issuing_cycle_is_late_icon_cycle(self) -> None:
        got = sc.assemble_gauge("2009", raw(future=future().clear()), ISSUE)
        assert isinstance(got, sc.GaugeFailure)
        assert got.reason is sc.Reason.LATE_ICON_CYCLE

    def test_twenty_members_is_late_icon_cycle(self) -> None:
        got = sc.assemble_gauge("2009", raw(future=future(members=20)), ISSUE)
        assert isinstance(got, sc.GaugeFailure)
        assert got.reason is sc.Reason.LATE_ICON_CYCLE

    def test_older_cycle_is_never_used_for_the_future_leg(self) -> None:
        older = future(ISSUE - timedelta(hours=6))
        got = sc.assemble_gauge("2009", raw(future=older), ISSUE)
        assert isinstance(got, sc.GaugeFailure)
        assert got.reason is sc.Reason.LATE_ICON_CYCLE

    def test_member_with_a_missing_step_is_future_weather(self) -> None:
        f = future().filter(
            ~((pl.col("member_id") == 3) & (pl.col("valid_time") == ISSUE + 10 * H))
        )
        got = sc.assemble_gauge("2009", raw(future=f), ISSUE)
        assert isinstance(got, sc.GaugeFailure)
        assert got.reason is sc.Reason.FUTURE_WEATHER

    def test_incomplete_past_leg_is_past_weather(self) -> None:
        cp = control_past().filter(pl.col("valid_time") != ISSUE - 30 * H)
        got = sc.assemble_gauge("2009", raw(control_past=cp), ISSUE)
        assert isinstance(got, sc.GaugeFailure)
        assert got.reason is sc.Reason.PAST_WEATHER


class TestLeakage:
    def test_data_stamped_after_the_issue_changes_nothing(self) -> None:
        base = sc.assemble_gauge("2009", raw(), ISSUE)
        later = ISSUE + timedelta(hours=7)
        extra_q = pl.DataFrame(
            {
                "station_code": "2009",
                "valid_time_utc": hours(ISSUE, later),
                "truth": 9999.0,
            },
            schema=hourly_q().schema,
        )
        extra_cp = (
            control_past(later)
            .with_columns(pl.col("precip") * 0 + 777.0)
            .filter(pl.col("cycle_time") > ISSUE - timedelta(hours=6))
        )
        extra_re = pl.DataFrame(
            {"day": [DAY0, DAY0 + timedelta(days=1)], "precip": 555.0, "t2m": 55.0},
            schema=reanalysis().schema,
        )
        got = sc.assemble_gauge(
            "2009",
            raw(
                hourly_q=pl.concat([hourly_q(), extra_q]),
                control_past=pl.concat([control_past(), extra_cp]),
                future=pl.concat([future(), future(later)]),
                reanalysis=pl.concat([reanalysis(), extra_re]),
            ),
            ISSUE,
        )
        assert isinstance(base, sc.GaugeInputs)
        assert isinstance(got, sc.GaugeInputs)
        for name in ("past3h", "past_daily", "future3h", "future_daily"):
            assert getattr(got, name).equals(getattr(base, name)), name


class FakeResult:
    def fetchall(self) -> list[Any]:
        return []

    def scalar_one(self) -> Any:
        return 0


class FakeConnection:
    def __init__(self) -> None:
        self.statements: list[str] = []

    def execute(self, statement: Any, parameters: Any = None) -> FakeResult:
        self.statements.append(str(statement).strip())
        return FakeResult()


class TestReadOnly:
    def test_every_statement_follows_set_transaction_read_only(
        self, tmp_path: Path
    ) -> None:
        conn = FakeConnection()
        session = sr.ReadOnlySession(conn)
        station = {"id": "sid", "area_km2": 1.0, "attributes": {}}
        sr.fetch_raw(session, station, "2009", ISSUE, tmp_path)
        sr.stations_with_full_cycle(session, ["2009"], ISSUE)
        assert conn.statements[0] == "SET TRANSACTION READ ONLY"
        assert len(conn.statements) > 4
        assert all(
            s.upper().startswith(("SELECT", "WITH")) for s in conn.statements[1:]
        )

    def test_a_write_statement_is_refused_before_it_reaches_the_connection(
        self,
    ) -> None:
        conn = FakeConnection()
        session = sr.ReadOnlySession(conn)
        with pytest.raises(sr.ReadOnlyViolationError):
            session.execute(sa.text("UPDATE observations SET value = 0"))
        assert conn.statements == ["SET TRANSACTION READ ONLY"]


class FakeEngineConnection(FakeConnection):
    def __enter__(self) -> FakeEngineConnection:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def good_inputs() -> sc.GaugeInputs:
    got = sc.assemble_gauge("2009", raw(), ISSUE)
    assert isinstance(got, sc.GaugeInputs)
    return got


def fake_predict(
    bundle: dict[str, dict[str, pl.DataFrame]], statics: pl.DataFrame, issue: datetime
) -> tuple[list[pl.DataFrame], str | None]:
    z = np.ones(core.FUTURE_STEPS)
    tables = [
        core.long_rows(
            model=sr.MODEL,
            station_code=code,
            issue=issue,
            start_stamps=core.bin_starts_from(issue),
            q25=z,
            q50=2 * z,
            q75=3 * z,
            q_min=0.5 * z,
            q_max=4 * z,
        )
        for code in bundle
    ]
    return tables, None


def cfg(out: Path, codes: list[str], **over: Any) -> sr.RunConfig:
    base: dict[str, Any] = {
        "out": out,
        "hourly_dir": out / "none",
        "live_dir": None,
        "auto": False,
        "model_dir": out / "model",
        "gauges": codes,
        "issue": ISSUE,
        "wait_icon": timedelta(0),
        "allow_missed": False,
        "missed_after": timedelta(hours=12),
        "device": "cpu",
    }
    return sr.RunConfig(**{**base, **over})


@pytest.fixture
def patched(monkeypatch: pytest.MonkeyPatch) -> None:
    def load_station(_conn: Any, code: str) -> dict[str, Any]:
        return {"id": code, "area_km2": 100.0, "attributes": {}}

    def statics_row(code: str, _station: dict[str, Any]) -> dict[str, Any]:
        if code == "2024":
            raise SystemExit("gauge 2024: statics missing ['area']")
        return {"station_code": code, "area_bafu_km2": 100.0}

    def fetch_raw(
        _s: Any, _st: Any, code: str, _i: datetime, _d: Path, _l: Path | None = None
    ) -> sc.RawGaugeData:
        match code:
            case "2011":
                return raw(hourly_q=drop_hours(hourly_q(), DAY0 - timedelta(days=9), 5))
            case "2016":
                return raw(future=future().clear())
            case "2018":
                raise RuntimeError("boom")
            case _:
                return raw()

    monkeypatch.setattr(sr, "load_station", load_station)
    monkeypatch.setattr(sr, "statics_row", statics_row)
    monkeypatch.setattr(sr, "fetch_raw", fetch_raw)


CODES = ["2009", "2011", "2016", "2018", "2024"]


class TestRun:
    def run(self, out: Path, **over: Any) -> sr.RunResult:
        conn = FakeEngineConnection()

        @contextmanager
        def connect():  # noqa: ANN202
            yield conn

        clock_now = over.pop("now", ISSUE + timedelta(minutes=40))
        return sr.run(
            cfg(out, CODES, **over),
            clock=lambda: clock_now,
            connect=connect,
            make_predict=lambda: (fake_predict, "abc"),
        )

    def test_forecast_and_failure_rows_with_reasons_and_no_exception(
        self, tmp_path: Path, patched: None
    ) -> None:
        result = self.run(tmp_path / "out")
        assert set(result.forecasts["station_code"].unique()) == {"2009"}  # type: ignore[index]
        reasons = {c: f.reason.value for c, f in result.failures.items()}
        assert reasons == {
            "2011": "past_discharge",
            "2016": "late_icon_cycle",
            "2018": "internal_error",
            "2024": "statics",
        }
        out = tmp_path / "out"
        fc = pl.read_parquet(out / "forecasts.parquet")
        assert fc["valid_time_utc"].min() == ISSUE + timedelta(hours=3)
        assert fc["lead_hours"].min() == 3.0
        assert fc["issue_time_utc"].unique().to_list() == [ISSUE]
        assert pl.read_parquet(out / "failures.parquet").height == 4
        beat = pl.read_parquet(out / "heartbeat.parquet")
        assert beat["status"].to_list() == ["ok"]
        assert beat["n_forecast_gauges"].to_list() == [1]

    def test_scheduled_mode_does_nothing_when_the_issue_already_has_a_heartbeat(
        self, tmp_path: Path, patched: None
    ) -> None:
        out = tmp_path / "out"
        now = ISSUE + timedelta(hours=7, minutes=10)
        kw = {"issue": None, "auto": True}
        conn = FakeEngineConnection()

        @contextmanager
        def connect():  # noqa: ANN202
            yield conn

        def go() -> sr.RunResult:
            return sr.run(
                cfg(out, CODES, **kw),
                clock=lambda: now,
                connect=connect,
                make_predict=lambda: (fake_predict, ""),
            )

        first, second = go(), go()
        assert first.issue == ISSUE
        assert first.status == "ok"
        assert second.status == "skipped"
        assert pl.read_parquet(out / "heartbeat.parquet").height == 1

    def test_rerun_replaces_rows_of_the_same_issue(
        self, tmp_path: Path, patched: None
    ) -> None:
        self.run(tmp_path / "out")
        self.run(tmp_path / "out")
        assert pl.read_parquet(tmp_path / "out" / "heartbeat.parquet").height == 1
        assert (
            pl.read_parquet(tmp_path / "out" / "forecasts.parquet").height
            == core.FUTURE_STEPS
        )

    def test_nothing_is_written_outside_the_output_directory(
        self, tmp_path: Path, patched: None
    ) -> None:
        (tmp_path / "other").mkdir()
        self.run(tmp_path / "work" / "out")
        written = {p.relative_to(tmp_path) for p in tmp_path.rglob("*")}
        assert all(
            p.parts[:2] == ("work", "out") or p.parts[0] in {"work", "other"}
            for p in written
        )
        assert list((tmp_path / "other").iterdir()) == []

    def test_issue_older_than_twelve_hours_is_recorded_missed_and_not_run(
        self, tmp_path: Path
    ) -> None:
        result = self.run(tmp_path / "out", now=ISSUE + timedelta(hours=12, minutes=5))
        assert result.status == "missed"
        failures = pl.read_parquet(tmp_path / "out" / "failures.parquet")
        assert failures["reason"].unique().to_list() == ["missed"]
        assert failures.height == len(CODES)

    def test_database_down_is_a_failure_table_not_an_exception(
        self, tmp_path: Path
    ) -> None:
        def connect() -> Any:
            raise sa.exc.OperationalError("connect", {}, Exception("refused"))

        result = sr.run(
            cfg(tmp_path / "out", CODES),
            clock=lambda: ISSUE,
            connect=connect,
            make_predict=lambda: (fake_predict, ""),
        )
        assert result.status == "infrastructure_failure"
        assert len(result.failures) == len(CODES)
        assert not (tmp_path / "out" / "heartbeat.parquet").exists()

    def test_model_refusal_of_the_batch_falls_back_to_one_gauge_at_a_time(
        self, tmp_path: Path
    ) -> None:
        ready = {"2009": good_inputs(), "2011": good_inputs()}

        def picky(
            bundle: dict[str, dict[str, pl.DataFrame]], s: pl.DataFrame, issue: datetime
        ) -> tuple[list[pl.DataFrame], str | None]:
            if "2011" in bundle:
                return [], "ModelFailure: bad gauge"
            return fake_predict(bundle, s, issue)

        table, failures = sr.forecast_gauges(ready, pl.DataFrame(), ISSUE, picky)
        assert table is not None
        assert table["station_code"].unique().to_list() == ["2009"]
        assert failures["2011"].reason is sc.Reason.MODEL_FAILURE
        assert set(table["icon_filled_days"].unique()) == {0}


def _clock(start: datetime, step: timedelta = timedelta(0)) -> Any:
    state = {"t": start}

    def now() -> datetime:
        t = state["t"]
        state["t"] = t + step
        return t

    return now


def _connect_counting(counter: list[int]) -> Any:
    @contextmanager
    def connect():  # noqa: ANN202
        counter.append(1)
        yield FakeEngineConnection()

    return connect


class TestInfrastructureFailures:
    def _run(self, out: Path, clock: Any, connect: Any, **over: Any) -> sr.RunResult:
        return sr.run(
            cfg(out, CODES, **over),
            clock=clock,
            connect=connect,
            make_predict=lambda: (fake_predict, ""),
        )

    def test_database_down_writes_no_heartbeat_so_auto_retries(
        self, tmp_path: Path, patched: None
    ) -> None:
        def down() -> Any:
            raise sa.exc.OperationalError("connect", {}, Exception("refused"))

        out = tmp_path / "out"
        now = ISSUE + timedelta(hours=7)
        first = self._run(out, _clock(now), down, issue=None, auto=True)
        assert first.status == "infrastructure_failure"
        assert not (out / "heartbeat.parquet").exists()
        again = self._run(
            out, _clock(now), _connect_counting([]), issue=None, auto=True
        )
        assert again.status != "skipped"  # the next 15-minute start tries again

    def test_database_error_inside_a_gauge_query_is_routed_the_same_way(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def boom(*_a: Any, **_k: Any) -> Any:
            raise sa.exc.OperationalError("select", {}, Exception("server closed"))

        monkeypatch.setattr(sr, "load_station", boom)
        got = self._run(tmp_path / "out", _clock(ISSUE), _connect_counting([]))
        assert got.status == "infrastructure_failure"
        assert not (tmp_path / "out" / "heartbeat.parquet").exists()

    def test_every_gauge_raising_is_infrastructure_not_data(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(sr, "load_station", lambda _c, code: {"id": code})
        monkeypatch.setattr(sr, "statics_row", lambda code, _s: {"station_code": code})

        def raises(*_a: Any, **_k: Any) -> Any:
            raise RuntimeError("transaction aborted")

        monkeypatch.setattr(sr, "fetch_raw", raises)
        got = self._run(tmp_path / "out", _clock(ISSUE), _connect_counting([]))
        assert got.status == "infrastructure_failure"
        assert not (tmp_path / "out" / "heartbeat.parquet").exists()

    def test_past_the_cutoff_the_failure_is_recorded_with_a_heartbeat(
        self, tmp_path: Path
    ) -> None:
        def down() -> Any:
            raise sa.exc.OperationalError("connect", {}, Exception("refused"))

        clock = _clock(ISSUE + timedelta(hours=11, minutes=55), timedelta(minutes=10))
        got = self._run(tmp_path / "out", clock, down)
        assert got.status == "infrastructure_failure"
        beat = pl.read_parquet(tmp_path / "out" / "heartbeat.parquet")
        assert beat["status"].to_list() == ["infrastructure_failure"]

    def test_missing_database_url_is_a_clear_failure_not_a_key_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("DATABASE_URL", raising=False)
        with pytest.raises(sa.exc.SQLAlchemyError, match="DATABASE_URL"):
            sr._connect()

    def test_main_exits_non_zero_on_infrastructure_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("DATABASE_URL", raising=False)
        code = sr.main(
            [
                "--out",
                str(tmp_path / "out"),
                "--issue",
                "2026-11-13T12:00Z",
                "--allow-missed",
                "--gauges",
                "2009",
            ]
        )
        assert code == 1


class TestRerunAndRoster:
    def test_rerun_without_forecasts_removes_the_old_forecast_rows(
        self, tmp_path: Path, patched: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        out = tmp_path / "out"
        TestRun().run(out)
        assert pl.read_parquet(out / "forecasts.parquet").height > 0
        monkeypatch.setattr(
            sr, "fetch_raw", lambda *_a, **_k: raw(future=future().clear())
        )
        again = TestRun().run(out)
        assert again.forecasts is None
        assert pl.read_parquet(out / "forecasts.parquet").is_empty()

    def test_no_gauge_is_both_forecast_and_failed(
        self, tmp_path: Path, patched: None
    ) -> None:
        out = tmp_path / "out"
        TestRun().run(out)
        done = set(pl.read_parquet(out / "forecasts.parquet")["station_code"])
        failed = set(pl.read_parquet(out / "failures.parquet")["station_code"])
        assert done and failed
        assert done.isdisjoint(failed)

    def test_roster_is_the_40_gauges_without_the_litre_per_second_stations(
        self,
    ) -> None:
        assert len(sr.GAUGES) == 40
        assert set(sr.GAUGES).isdisjoint({"2251", "2252", "2206", "2414"})


class TestLockAndWait:
    def test_a_second_concurrent_run_does_nothing(
        self, tmp_path: Path, patched: None
    ) -> None:
        import fcntl

        out = tmp_path / "out"
        out.mkdir()
        with (out / ".lock").open("w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            got = TestRun().run(out)
        assert got.status == "locked"
        assert not (out / "heartbeat.parquet").exists()

    def test_late_icon_cycle_after_the_wait_and_no_transaction_during_sleeps(
        self, tmp_path: Path, patched: None
    ) -> None:
        opened: list[int] = []
        open_during_sleep: list[int] = []
        depth = {"n": 0}

        @contextmanager
        def connect():  # noqa: ANN202
            depth["n"] += 1
            opened.append(1)
            try:
                yield FakeEngineConnection()
            finally:
                depth["n"] -= 1

        t = {"now": ISSUE + timedelta(hours=7)}

        def sleep(seconds: float) -> None:
            open_during_sleep.append(depth["n"])
            t["now"] += timedelta(seconds=seconds)

        got = sr.run(
            cfg(tmp_path / "out", ["2016"], wait_icon=timedelta(minutes=45)),
            clock=lambda: t["now"],
            connect=connect,
            make_predict=lambda: (fake_predict, ""),
            sleep=sleep,
        )
        assert got.failures["2016"].reason is sc.Reason.LATE_ICON_CYCLE
        assert len(open_during_sleep) >= 40  # polled about once a minute
        assert set(open_during_sleep) == {0}
        assert len(opened) > len(open_during_sleep)  # one connection per poll + gather


class TestPastCycleBoundary:
    def test_cycle_at_issue_minus_6h_is_used_cycle_at_issue_is_not(self) -> None:
        six = timedelta(hours=6)
        rows = [
            (ISSUE - six, ISSUE - 3 * H, 1.0, 1.0),
            (ISSUE, ISSUE - 3 * H, 9.0, 9.0),
            (ISSUE - 5 * H, ISSUE - 3 * H, 8.0, 8.0),
        ]
        cp = pl.DataFrame(
            rows,
            schema={
                "cycle_time": core.TS,
                "valid_time": core.TS,
                "precip": pl.Float64,
                "t2m": pl.Float64,
            },
            orient="row",
        )
        cut = sc.cut_at_issue(raw(control_past=cp), ISSUE)
        assert cut.control_past["precip"].to_list() == [1.0]


class TestModelInputs:
    def test_valid_time_is_the_step_end(self) -> None:
        z = np.ones(core.FUTURE_STEPS)
        got = core.long_rows(
            model="m",
            station_code="2009",
            issue=ISSUE,
            start_stamps=core.bin_starts_from(ISSUE),
            q25=z,
            q50=z,
            q75=z,
            q_min=z,
            q_max=z,
        )
        assert got["valid_time_utc"][0] == ISSUE + timedelta(hours=3)
        assert got["lead_hours"][0] == 3.0

    def test_observed_discharge_carries_available_at_not_after_the_issue(self) -> None:
        import m3_run_model as mrm

        seen: dict[str, pl.DataFrame] = {}

        class Series:
            def __init__(self, unit: Any, data: pl.DataFrame) -> None:
                self.data = data

        class FakeFi:
            class SpatialRepresentation:
                BASIN_AVERAGE = "ba"

            @staticmethod
            def InputSeries(unit: Any, data: pl.DataFrame) -> Series:  # noqa: N802
                seen[f"{len(seen)}:{data.columns[1]}"] = data
                return Series(unit, data)

            SpatialInputs = staticmethod(lambda data: data)
            DynamicInputs = staticmethod(lambda past_known, future_known: None)
            StationInputs = staticmethod(lambda static, dynamic: dynamic)

        v = SimpleNamespace(unit="u")
        spec = SimpleNamespace(
            data={
                "ba": SimpleNamespace(
                    past_known={"p": {"discharge": v, "precipitation": v}},
                    future_known={"f": {"precipitation": v}},
                )
            }
        )
        req = SimpleNamespace(
            dynamic={timedelta(hours=3): spec, timedelta(days=1): spec}, static=[]
        )
        got = sc.assemble_gauge("2009", raw(), ISSUE)
        assert isinstance(got, sc.GaugeInputs)
        mrm.station_inputs(
            FakeFi,
            req,
            statics={},
            area_km2=100.0,
            issue=ISSUE,
            past3=got.past3h,
            pastd=got.past_daily,
            fut3=got.future3h.filter(pl.col("member_id") == 0),
            futd=got.future_daily.filter(pl.col("member_id") == 0),
        )
        discharge = [d for k, d in seen.items() if k.endswith("discharge")]
        assert len(discharge) == 2  # the 3-hourly and the daily leg
        for frame in discharge:
            avail = frame["available_at_us"].max()
            assert datetime.fromtimestamp(avail / 1e6, UTC) <= ISSUE
            assert frame["available_at_us"].null_count() == 0
