from pathlib import Path

import pytest

from sapphire_flow.cli.import_manual_stage import _parser, load_request
from sapphire_flow.exceptions import ConfigurationError

TEXT = (
    "Staff Gauge Readings of Station: 445 in m\n2024\n"
    "01/Jan/2024,08:00,1.0\n01/Jan/2024,12:00,1.1\n"
)


def args(path: Path, *extra: str) -> list[str]:
    return [
        "--file",
        str(path),
        "--tenant",
        "chwrr",
        "--delivery-id",
        "d1",
        "--stage-reference",
        "assumed_same_as_rating",
        "--operator",
        "op",
        *extra,
    ]


class TestLoadRequest:
    def test_parses_the_file_and_binds_the_original_digest(
        self, tmp_path: Path
    ) -> None:
        source = tmp_path / "GHT_445.txt"
        source.write_text(TEXT)
        request = load_request(_parser().parse_args(args(source)))
        assert request.file.station_code == "445"
        assert len(request.sha256) == 64
        assert request.source_file == "GHT_445.txt"
        assert request.supersede is False

    def test_checkout_sources_are_refused(self, tmp_path: Path) -> None:
        source = tmp_path / "GHT_445.txt"
        source.write_text(TEXT)
        (tmp_path / ".git").mkdir()
        with pytest.raises(ConfigurationError, match="outside checkout"):
            load_request(_parser().parse_args(args(source)))

    def test_an_unknown_stage_reference_is_refused(self, tmp_path: Path) -> None:
        source = tmp_path / "GHT_445.txt"
        source.write_text(TEXT)
        with pytest.raises(SystemExit):
            _parser().parse_args([*args(source)[:7], "invented", *args(source)[8:]])
