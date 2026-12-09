"""Plan 545: the two restricted reference tables have exactly one reader (the
diagnose endpoint's reader) and one writer each. A new module that touches them is
a design decision, so it must be added here deliberately."""

from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / "src" / "sapphire_flow"
ALLOWED = {
    "manual_stage_readings": {
        "db/metadata.py",
        "store/manual_stage_store.py",
        "services/manual_stage_import.py",  # docstring: the writer
        "api/level_correction_diagnosis.py",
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
