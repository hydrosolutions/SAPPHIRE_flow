"""``[backup]`` — what the nightly ``backup-database`` dump keeps and skips.

Declared per deployment in ``config.toml`` / the host overlay and validated at
config load, so a bad host config fails at deploy time and not at 02:00. The
backup worker reads it with ``load_backup_config`` (merged base + overlay) and
never needs a database credential for it; ``DeploymentConfig.backup`` carries
the same model so every other service that loads the config validates it too.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

DEFAULT_KEEP_COUNT = 1

# Tables whose DATA is left out of the nightly dump (schema is still dumped): the
# NWP forecast cache and the forecast-evidence data. The set must be CLOSED under
# foreign-key reference — every table referencing an excluded table is excluded
# too — or `pg_restore --single-transaction --exit-on-error` aborts when the
# foreign key cannot find its parent rows. Edges (db/metadata.py):
#   forecast_evidence.{snapshot,artifact}_sha256 -> forecast_evidence_blobs
#   forecast_preservation_attestations.forecast_id -> forecast_evidence
#   forecast_weather_summaries.forecast_id -> forecast_evidence
#   protected_backup_forecast_proofs.{attestation_id,backup_id,forecast_id}
#       -> forecast_preservation_attestations
# `validate_exclude_table_data` re-checks this against the live metadata. The
# protected evidence backup (ops/evidence_backup_host.py) is a separate, full dump.
DEFAULT_EXCLUDE_TABLE_DATA: tuple[str, ...] = (
    "weather_forecasts",
    "forecast_evidence_blobs",
    "forecast_evidence",
    "forecast_preservation_attestations",
    "forecast_weather_summaries",
    "protected_backup_forecast_proofs",
)

_TABLE_NAME_RE = re.compile(r"[a-z_][a-z0-9_]{0,62}")


def validate_exclude_table_data(names: Sequence[str]) -> tuple[str, ...]:
    """Return the de-duplicated names, or raise ``ValueError``.

    Every name must be a plain lower-case identifier (nothing can smuggle a
    pg_dump option or a wildcard pattern into the argument list), must be a
    table that exists, and the set must be closed under foreign keys."""
    bad = [name for name in names if not _TABLE_NAME_RE.fullmatch(name)]
    if bad:
        raise ValueError(
            f"table names must be plain identifiers ([a-z_][a-z0-9_]*), got {bad!r}"
        )
    unique = tuple(dict.fromkeys(names))

    from sapphire_flow.db.metadata import metadata

    unknown = sorted(set(unique) - set(metadata.tables))
    if unknown:
        raise ValueError(
            f"names tables that do not exist: {unknown!r}; "
            "pg_dump would silently match nothing"
        )
    excluded = set(unique)
    missing = sorted(
        {
            table.name: None
            for table in metadata.tables.values()
            if table.name not in excluded
            for fk in table.foreign_keys
            if fk.column.table.name in excluded
        }
    )
    if missing:
        raise ValueError(
            f"not closed under foreign keys: {missing!r} reference excluded "
            "tables, so a restore of the dump would fail. Add them to the "
            f"list, or set it empty. Got {list(unique)!r}"
        )
    return unique


class BackupConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    keep_count: int = Field(default=DEFAULT_KEEP_COUNT, ge=1, strict=True)
    exclude_table_data: tuple[str, ...] = DEFAULT_EXCLUDE_TABLE_DATA

    @field_validator("exclude_table_data")
    @classmethod
    def _exclude_table_data_is_restorable(
        cls, value: tuple[str, ...]
    ) -> tuple[str, ...]:
        return validate_exclude_table_data(value)


def load_backup_config(config_path: Path | str) -> BackupConfig:
    """Read ``[backup]`` from the MERGED SAPPHIRE_CONFIG TOML (same
    ``load_merged_toml`` + ``SAPPHIRE_CONFIG_OVERLAY`` resolution as every other
    config reader). Absent section means the code defaults."""
    from pathlib import Path as _Path

    from sapphire_flow.config._overlay import (
        _resolve_overlay_paths,  # pyright: ignore[reportPrivateUsage]
        load_merged_toml,
    )

    merged = cast(
        "dict[str, Any]",
        load_merged_toml(_Path(config_path), _resolve_overlay_paths()),
    )
    return BackupConfig.model_validate(merged.get("backup", {}))
