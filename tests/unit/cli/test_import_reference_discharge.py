from pathlib import Path

import pytest

from sapphire_flow.cli.import_reference_discharge import _parser, load_request
from sapphire_flow.exceptions import ConfigurationError

TEXT = "Daily Flow of Station: 445 in m3/s\n2024\n01/Jan/2024,10\n02/Jan/2024,11\n"


def args(path: Path, *extra: str) -> list[str]:
    return [
        "--file",
        str(path),
        "--tenant",
        "chwrr",
        "--delivery-id",
        "d1",
        "--operator",
        "op",
        *extra,
    ]


class TestLoadRequest:
    def test_parses_the_file_and_binds_the_original_digest(
        self, tmp_path: Path
    ) -> None:
        source = tmp_path / "DFL_445.txt"
        source.write_text(TEXT)
        request = load_request(_parser().parse_args(args(source)))
        assert request.file.station_code == "445"
        assert len(request.sha256) == 64
        assert request.source_file == "DFL_445.txt"

    def test_checkout_sources_are_refused(self, tmp_path: Path) -> None:
        source = tmp_path / "DFL_445.txt"
        source.write_text(TEXT)
        (tmp_path / ".git").mkdir()
        with pytest.raises(ConfigurationError, match="outside checkout"):
            load_request(_parser().parse_args(args(source)))

    def test_a_file_named_for_another_station_is_refused(self, tmp_path: Path) -> None:
        source = tmp_path / "DFL_446.txt"
        source.write_text(TEXT)
        with pytest.raises(ConfigurationError, match="File name"):
            load_request(_parser().parse_args(args(source)))
