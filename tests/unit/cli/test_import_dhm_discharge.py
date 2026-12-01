import hashlib
import json
from pathlib import Path

import pytest

from sapphire_flow.cli.import_dhm_discharge import load_manifest
from sapphire_flow.exceptions import ConfigurationError


def manifest(tmp_path: Path) -> Path:
    source = tmp_path / "DFL_445.txt"
    source.write_text("Daily Flow of Station: 445 in m3/s\n2013\n01/Jan/2013,10\n")
    path = tmp_path / "manifest.json"
    path.write_text(
        json.dumps(
            {
                "tenant": "chwrr",
                "network": "dhm",
                "delivery_id": "dhm-barkhk-2026-10-04",
                "files": [
                    {
                        "station_code": "445",
                        "path": source.name,
                        "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                    }
                ],
            }
        )
    )
    return path


class TestLoadManifest:
    def test_parses_verified_original(self, tmp_path: Path) -> None:
        files = load_manifest(manifest(tmp_path))
        assert files[0].source.station_code == "445"

    def test_changed_file_is_refused(self, tmp_path: Path) -> None:
        path = manifest(tmp_path)
        (tmp_path / "DFL_445.txt").write_text("changed")
        with pytest.raises(ConfigurationError, match="digest mismatch"):
            load_manifest(path)

    def test_wrong_station_header_is_refused(self, tmp_path: Path) -> None:
        path = manifest(tmp_path)
        content = json.loads(path.read_text())
        content["files"][0]["station_code"] = "620"
        path.write_text(json.dumps(content))
        with pytest.raises(ConfigurationError, match="station does not match"):
            load_manifest(path)

    def test_checkout_sources_are_refused(self, tmp_path: Path) -> None:
        path = manifest(tmp_path)
        (tmp_path / ".git").mkdir()
        with pytest.raises(ConfigurationError, match="outside checkout"):
            load_manifest(path)
