"""Plan 545: the two restricted reference tables have exactly one reader (the
diagnose endpoint's reader) and one writer each. A new module that touches them is
a design decision, so it must be added here deliberately."""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "sapphire_flow"
OUTSIDE = [ROOT / "flows", ROOT / "scripts", ROOT / "tools"]
ALLOWED = {
    "manual_stage_readings": {
        "db/metadata.py",
        "store/manual_stage_store.py",
        "store/manual_check_store.py",  # reviewer-only overview check (plan M3)
        "services/manual_stage_import.py",  # docstring: the writer
        "api/level_correction_diagnosis.py",
        "api/routes/tables.py",
    },
    "reference_discharge_deliveries": {
        "db/metadata.py",
        "store/reference_discharge_store.py",
        "api/level_correction_diagnosis.py",  # preview digest: delivery ids only
        "api/routes/tables.py",
    },
    "reference_daily_discharge": {
        "db/metadata.py",
        "store/reference_discharge_store.py",
        "services/reference_discharge_import.py",  # docstring: the writer
        "api/level_correction_diagnosis.py",
        "api/routes/tables.py",
    },
}


@pytest.mark.parametrize("table", sorted(ALLOWED))
def test_only_the_expected_modules_name_the_table(table: str) -> None:
    users = {
        str(path.relative_to(SRC))
        for path in SRC.rglob("*.py")
        if table in path.read_text()
    }
    assert users == ALLOWED[table]


@pytest.mark.parametrize("table", sorted(ALLOWED))
def test_no_flow_script_or_tool_names_the_table(table: str) -> None:
    users = [
        str(path.relative_to(ROOT))
        for folder in OUTSIDE
        if folder.is_dir()
        for path in folder.rglob("*.py")
        if table in path.read_text()
    ]
    assert users == []
