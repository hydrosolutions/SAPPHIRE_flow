from pathlib import Path

import pytest

from sapphire_flow.adapters.dhm_files import (
    DhmFileFormatError,
    parse_daily_flow,
    parse_rating_tables,
    parse_staff_gauge,
)

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "dhm"


def test_daily_flow_keeps_declared_years_and_values() -> None:
    parsed = parse_daily_flow((FIXTURES / "synthetic_daily_flow.txt").read_text())
    assert parsed.station_code == "999"
    assert parsed.declared_years == (1985, 1987)
    assert [row.discharge_m3s for row in parsed.values] == [1.5, 2.0, 3.25]


def test_daily_flow_rejects_declared_year_absent_from_data() -> None:
    text = "Daily Flow of Station: 999 in m3/s\n 1985\n 1986\n01/Jan/1985,1\n"
    with pytest.raises(DhmFileFormatError, match="declared years do not match"):
        parse_daily_flow(text)


def test_daily_flow_rejects_non_numeric_value() -> None:
    text = "Daily Flow of Station: 999 in m3/s\n 1985\n01/Jan/1985,bad\n"
    with pytest.raises(DhmFileFormatError, match="invalid discharge") as error:
        parse_daily_flow(text)
    assert error.value.__suppress_context__ is True
    assert "bad" not in str(error.value)


def test_rating_tables_keep_repeated_labels_and_negative_stage() -> None:
    parsed = parse_rating_tables((FIXTURES / "synthetic_rating_tables.txt").read_text())
    assert parsed.station_code == "999"
    assert [block.rating_type_label for block in parsed.blocks] == ["3", "3"]
    assert parsed.blocks[0].points[0].stage_m == -0.1


def test_rating_tables_reject_truncated_block() -> None:
    text = (FIXTURES / "synthetic_rating_tables.txt").read_text()
    with pytest.raises(DhmFileFormatError, match="truncated rating block"):
        parse_rating_tables(text + "\nRating Type No =  4\n")


def test_rating_tables_reject_unknown_line_inside_block() -> None:
    text = (FIXTURES / "synthetic_rating_tables.txt").read_text()
    with pytest.raises(DhmFileFormatError, match="unknown rating-block line"):
        parse_rating_tables(
            text.replace("0,2\n--------------------", "unknown\n--------------------")
        )


STAFF = (
    "Staff Gauge Readings of Station: 999 in m\n2024\n"
    "02/Jan/2024,08:00,1.50\n01/Jan/2024,16:00,1.25\n01/Jan/2024,08:00,1.00\n"
)


class TestParseStaffGauge:
    def test_rows_are_sorted_and_converted_from_nepal_local_time_to_utc(self) -> None:
        parsed = parse_staff_gauge(STAFF)
        assert parsed.station_code == "999"
        assert [r.stage_m for r in parsed.readings] == [1.0, 1.25, 1.5]
        assert [r.timestamp.isoformat() for r in parsed.readings] == [
            "2024-01-01T02:15:00+00:00",
            "2024-01-01T10:15:00+00:00",
            "2024-01-02T02:15:00+00:00",
        ]

    def test_midnight_local_reading_falls_on_the_previous_utc_day(self) -> None:
        text = "Staff Gauge Readings of Station: 999 in m\n2024\n01/Jan/2024,00:00,1\n"
        (reading,) = parse_staff_gauge(text).readings
        assert reading.timestamp.isoformat() == "2023-12-31T18:15:00+00:00"

    def test_date_format_is_explicit_per_file(self) -> None:
        text = "Staff Gauge Readings of Station: 999 in m\n2024\n2024-01-01,08:00,1\n"
        parsed = parse_staff_gauge(text, date_format="%Y-%m-%d")
        assert len(parsed.readings) == 1
        with pytest.raises(DhmFileFormatError, match="invalid date"):
            parse_staff_gauge(text)

    @pytest.mark.parametrize(
        ("text", "message"),
        [
            ("Daily Flow of Station: 9 in m3/s\n", "invalid staff-gauge title"),
            ("Staff Gauge Readings of Station: 9 in m\n2024\n", "no readings"),
            (
                "Staff Gauge Readings of Station: 9 in m\n2024\n01/Jan/2024,08:00,x\n",
                "invalid stage",
            ),
            (
                "Staff Gauge Readings of Station: 9 in m\n2024\n"
                "01/Jan/2024,08:00,nan\n",
                "non-finite stage",
            ),
            (
                "Staff Gauge Readings of Station: 9 in m\n2024\n01/Jan/2024,25:00,1\n",
                "invalid time",
            ),
            (
                "Staff Gauge Readings of Station: 9 in m\n2024\n01/Jan/2024,08:00\n",
                "unknown staff-gauge line",
            ),
            (
                "Staff Gauge Readings of Station: 9 in m\n2024\n"
                "01/Jan/2024,08:00,1\n01/Jan/2024,08:00,2\n",
                "duplicate timestamp",
            ),
            (
                "Staff Gauge Readings of Station: 9 in m\n2023\n01/Jan/2024,08:00,1\n",
                "declared years do not match",
            ),
        ],
    )
    def test_rejects_malformed_files(self, text: str, message: str) -> None:
        with pytest.raises(DhmFileFormatError, match=message):
            parse_staff_gauge(text)


_H = "Daily Flow of Station: 1 in m3/s\n2024\n"


class TestParseDailyFlowRealLayout:
    """The DFL layout of the delivered files (Plan 545 M0b), built synthetically:
    CRLF line ends, a byte-order mark, year lines with a trailing blank, a station
    code with a decimal point."""

    TEXT = (
        "Daily Flow of Station: 604.5 in m3/s\r\n 2024 \r\n 2025 \r\n"
        "31/Dec/2024,400\r\n01/Jan/2025,12.5 \r\n"
    )

    def test_parses_crlf_trailing_blanks_and_decimal_station_code(self) -> None:
        parsed = parse_daily_flow(self.TEXT.lstrip("﻿"))
        assert parsed.station_code == "604.5"
        assert parsed.declared_years == (2024, 2025)
        assert [(v.day.isoformat(), v.discharge_m3s) for v in parsed.values] == [
            ("2024-12-31", 400.0),
            ("2025-01-01", 12.5),
        ]

    @pytest.mark.parametrize(
        ("text", "message"),
        [
            (
                _H + "02/Jan/2024,1\n01/Jan/2024,1\n",
                "ascending",
            ),
            (
                _H + "01/Jan/2024,1\n01/Jan/2024,2\n",
                "duplicate date",
            ),
            (_H + "01/Jan/2024,-1\n", "negative"),
            (_H + "01/Jan/2024,nan\n", "non-finite"),
            (
                _H + "01/Jan/2024,-999.9x\n",
                "invalid",
            ),
            (_H + "1/1/2024,5\n", "unknown"),
        ],
    )
    def test_rejects_malformed_rows(self, text: str, message: str) -> None:
        with pytest.raises(DhmFileFormatError, match=message):
            parse_daily_flow(text)
